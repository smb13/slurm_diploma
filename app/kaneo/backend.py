import base64
import binascii
import re
from email.message import Message
from html import escape, unescape
from itertools import chain
from pathlib import Path
from time import sleep
from unicodedata import normalize
from urllib.parse import unquote

import requests
from pydantic import BaseModel

WORKSPACE = "slurm-diploma"
PROJECT = "DIP"
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FILES = 5
ASSET_PATH = re.compile(r"/api/asset/([a-zA-Z0-9_-]+)")


class KaneoError(RuntimeError):
    pass


class KaneoNotFound(KaneoError):
    pass


class Attachment(BaseModel):
    filename: str
    content_type: str = "application/octet-stream"
    content_base64: str

    def decode(self):
        if not self.filename.strip() or any(ord(char) < 32 for char in self.filename):
            raise ValueError("У файла должно быть корректное имя.")
        if len(self.content_base64) > 4 * ((MAX_FILE_BYTES + 2) // 3):
            raise ValueError("Максимальный размер файла — 10 МиБ.")
        try:
            content = base64.b64decode(self.content_base64, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("Содержимое файла должно быть передано в base64.") from None
        if not 0 < len(content) <= MAX_FILE_BYTES:
            raise ValueError("Размер файла должен быть больше нуля и не более 10 МиБ.")
        return content


def search_text(text):
    return normalize("NFKC", unquote(unescape(text))).casefold()


class Kaneo:
    def __init__(self, base_url: str, key_file: Path, public_url: str):
        self.api = base_url.rstrip("/") + "/api"
        self.public_api = public_url.rstrip("/") + "/api"
        self.key_file = key_file

    def __enter__(self):
        key = self.key_file.read_text().strip()
        if not key:
            raise KaneoError("Файл API-ключа Kaneo пуст.")
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {key}"
        return self

    def __exit__(self, *exc):
        self.session.close()

    def request(self, method, path, **kwargs):
        try:
            for attempt in range(2):
                response = self.session.request(
                    method, self.api + path, timeout=15, allow_redirects=False, **kwargs
                )
                if 200 <= response.status_code < 300:
                    return response
                status = response.status_code
                retry_after = response.headers.get("Retry-After", "")
                response.close()
                if attempt or status != 429 or not re.fullmatch(r"[1-9][0-9]?", retry_after):
                    break
                # Kaneo rejects rate-limited requests before running the operation.
                sleep(int(retry_after))
        except requests.RequestException:
            raise KaneoError("Kaneo не отвечает.") from None
        if status == 404:
            raise KaneoNotFound("Объект не найден в Kaneo.")
        if status == 429:
            raise KaneoError("Достигнут лимит запросов к Kaneo. Повторите позже.")
        raise KaneoError(f"Kaneo вернул HTTP {status} для {method} {path}.")

    def project_id(self):
        workspace = next(
            (item for item in self.request("GET", "/workspace").json()
             if item["slug"] == WORKSPACE), None,
        )
        if workspace:
            projects = self.request("GET", "/project", params={"workspaceId": workspace["id"]}).json()
            for project in projects:
                if project["slug"].upper() == PROJECT:
                    return project["id"]
        raise KaneoError(f"Проект {PROJECT} не найден в пространстве {WORKSPACE}.")

    def columns(self, project_id):
        return self.request("GET", f"/column/{project_id}").json()

    @staticmethod
    def result(task, columns):
        status = next((col["name"] for col in columns if col["slug"] == task["status"]), task["status"])
        return {"number": f"{PROJECT}-{task['number']}", "status": status}

    def description(self, task):
        if not task.get("descriptionDeferred"):
            return task.get("description") or ""
        offset, version = 0, None
        parts = []
        while offset is not None:
            params = {"offset": offset}
            if version is not None:
                params["version"] = version
            page = self.request("GET", f"/task/{task['id']}/description", params=params).json()
            parts.append(page["content"])
            offset, version = page["nextOffset"], page["version"]
        return "".join(parts)

    def asset_name(self, asset_id):
        # Kaneo exposes the original filename in Content-Disposition.
        try:
            with self.request("GET", f"/asset/{asset_id}", stream=True) as response:
                headers = Message()
                headers["Content-Disposition"] = response.headers.get("Content-Disposition", "")
                # Kaneo includes both an ASCII fallback and an RFC 5987 filename.
                extended = re.search(r"filename\*=UTF-8''([^;]+)", headers["Content-Disposition"], re.I)
                return unquote(extended[1]) if extended else headers.get_filename() or ""
        except KaneoNotFound:
            return ""

    def search(self, filename):
        return self.search_files([filename])

    def search_files(self, filenames):
        queries = {search_text(name.strip()) for name in filenames if name.strip()}
        if not queries:
            raise ValueError("Укажите имя файла или его часть.")
        project_id = self.project_id()
        columns = self.columns(project_id)
        matches = {}
        asset_names = {}
        page = 1
        while True:
            board = self.request("GET", f"/task/tasks/{project_id}", params={
                "page": page, "limit": 100, "sortBy": "number", "sortOrder": "asc",
            }).json()
            data = board["data"]
            tasks = chain(
                *(column["tasks"] for column in data["columns"]),
                data["archivedTasks"], data["plannedTasks"],
            )
            for task in tasks:
                description = self.description(task)
                normalized = search_text(description)
                match = any(query in normalized for query in queries)
                if not match:
                    comments = self.request("GET", f"/activity/{task['id']}").json()
                    text = "\n".join(
                        [description, *(item["content"] or "" for item in comments
                                        if item["type"] == "comment")]
                    )
                    for asset_id in dict.fromkeys(ASSET_PATH.findall(text)):
                        if asset_id not in asset_names:
                            asset_names[asset_id] = self.asset_name(asset_id)
                        asset_name = search_text(asset_names[asset_id])
                        if any(query in asset_name for query in queries):
                            match = True
                            break
                if match:
                    matches[task["id"]] = self.result(task, columns)
            if page >= board["pagination"]["totalPages"]:
                return list(matches.values())
            page += 1

    def task_workflow(self, number):
        number = number.strip().upper()
        if not re.fullmatch(r"DIP-[1-9][0-9]*", number):
            raise ValueError("Укажите номер задачи, например DIP-42.")
        project_id = self.project_id()
        columns = self.columns(project_id)
        task = self.request("GET", f"/task/by-ticket-id/{number}", params={"projectId": project_id}).json()
        return task, columns

    def transition(self, number, target, expected_status=None):
        target = target.strip()
        if not target:
            raise ValueError("Укажите целевой статус.")
        task, columns = self.task_workflow(number)
        matches = [
            col for col in columns
            if target.casefold() in (col["name"].casefold(), col["slug"].casefold())
        ]
        if not matches:
            raise ValueError(f"В проекте {PROJECT} отсутствует колонка «{target}».")
        if len(matches) > 1:
            raise ValueError(f"Статус «{target}» соответствует нескольким колонкам проекта {PROJECT}.")
        destination = matches[0]
        current = next((col for col in columns if col["slug"] == task["status"]), None)
        if current is None:
            raise ValueError(f"Текущий статус «{task['status']}» задачи {number} вне колонок доски.")
        if expected_status is not None and current["slug"] != expected_status:
            raise ValueError(f"Статус задачи {number} изменился. Текущая колонка «{current['name']}».")
        if destination["position"] <= current["position"]:
            raise ValueError(
                f"{number} сейчас в статусе «{current['name']}». "
                f"Колонка «{destination['name']}» должна находиться правее текущей."
            )
        updated = self.request("PUT", f"/task/status/{task['id']}", json={
            "status": destination["slug"],
        }).json()
        return self.result(updated, columns)

    def stage_file(self, project_id, file, content):
        path = f"/task/draft-upload/{project_id}"
        metadata = {
            "filename": file.filename,
            "contentType": file.content_type.strip() or "application/octet-stream",
            "size": len(content),
            "surface": "description",
        }
        upload = self.request("POST", path, json=metadata).json()
        try:
            with requests.put(
                upload["uploadUrl"], data=content, headers=upload["headers"],
                timeout=60, allow_redirects=False,
            ) as response:
                if not 200 <= response.status_code < 300:
                    raise KaneoError(f"Хранилище вложений вернуло HTTP {response.status_code}.")
        except requests.RequestException:
            raise KaneoError("Хранилище вложений недоступно.") from None
        asset = self.request("POST", f"{path}/finalize", json={**metadata, "key": upload["key"]}).json()
        url = f"{self.public_api}/asset/{asset['id']}"
        tag = (
            f'<kaneo-attachment url="{escape(url, quote=True)}" '
            f'filename="{escape(file.filename, quote=True)}" '
            f'mime-type="{escape(metadata["contentType"], quote=True)}" size="{len(content)}" />'
        )
        return asset["id"], tag

    def create(self, description, title, attachments):
        description = description.strip()
        if not description:
            raise ValueError("Укажите описание задачи.")
        title = title.strip() if title else description.splitlines()[0][:120]
        if not title:
            raise ValueError("Укажите название задачи.")
        if len(attachments) > MAX_FILES:
            raise ValueError(f"Можно приложить до {MAX_FILES} файлов.")
        files = [(file, file.decode()) for file in attachments]
        project_id = self.project_id()
        columns = self.columns(project_id)
        if not any(col["slug"] == "to-do" for col in columns):
            raise KaneoError(f"В проекте {PROJECT} отсутствует колонка To Do.")
        staged = [self.stage_file(project_id, file, content) for file, content in files]
        task = self.request("POST", f"/task/{project_id}", json={
            "title": title,
            "description": "\n\n".join([description, *(tag for _, tag in staged)]),
            "priority": "no-priority",
            "status": "to-do",
            "draftAssetIds": [asset_id for asset_id, _ in staged],
        }).json()
        return self.result(task, columns)
