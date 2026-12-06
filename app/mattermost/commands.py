import asyncio
import base64

import requests

from app.kaneo.backend import MAX_FILE_BYTES, MAX_FILES
from app.kaneo.client import call_tool

HELP = (
    "Команды Kaneo:\n"
    "- `поиск отчёт.pdf`\n"
    "- `статус DIP-42 In Progress` — выбрать колонку правее текущей\n"
    "- `создать Название` и описание со следующей строки. "
    "Прикрепите файлы к тому же сообщению."
)


def read_files(file_ids, base_url, token):
    if len(file_ids) > MAX_FILES:
        raise ValueError(f"Можно приложить до {MAX_FILES} файлов.")
    files = []
    with requests.Session() as session:
        session.headers["Authorization"] = f"Bearer {token}"
        for file_id in file_ids:
            url = f"{base_url}/api/v4/files/{file_id}"
            info = session.get(f"{url}/info", timeout=15)
            info.raise_for_status()
            metadata = info.json()
            if not 0 < metadata["size"] <= MAX_FILE_BYTES:
                raise ValueError("Размер каждого файла должен быть больше нуля и не более 10 МиБ.")
            with session.get(url, timeout=30, stream=True) as response:
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    content.extend(chunk)
                    if len(content) > MAX_FILE_BYTES:
                        raise ValueError("Максимальный размер файла — 10 МиБ.")
            files.append({
                "filename": metadata["name"],
                "content_type": metadata.get("mime_type") or "application/octet-stream",
                "content_base64": base64.b64encode(content).decode("ascii"),
            })
    return files


def command_reply(message, file_ids, base_url, token):
    parts = message.strip().split(maxsplit=1)
    if not parts:
        return HELP
    command = parts[0].casefold()
    argument = parts[1] if len(parts) == 2 else ""
    if command == "поиск" and argument:
        tool = "search_tasks_by_filename"
        arguments = {"filename": argument}
    elif command == "статус":
        args = argument.split(maxsplit=1)
        if len(args) != 2:
            return "Укажите номер задачи и целевой статус, например `статус DIP-42 Preview`."
        tool = "transition_task"
        arguments = {"number": args[0], "target": args[1]}
    elif command == "создать" and argument:
        title, _, description = argument.partition("\n")
        tool = "create_task"
        arguments = {
            "title": title.strip(), "description": description.strip() or title.strip(),
            "files": read_files(file_ids, base_url, token),
        }
    else:
        return HELP

    result = asyncio.run(call_tool(tool, arguments))
    if result.isError:
        text = next((item.text for item in result.content if item.type == "text"), "")
        detail = text.removeprefix(f"Error executing tool {tool}: ")
        return f"Операция Kaneo не выполнена. {detail}".rstrip()
    data = result.structuredContent
    if data is None:
        raise RuntimeError("MCP returned no structured result")
    if tool == "search_tasks_by_filename":
        tasks = data["tasks"]
        if not tasks:
            return "Подходящие задачи не найдены."
        lines = [f"- `{task['number']}` — {task['status']}" for task in tasks[:100]]
        if len(tasks) > 100:
            lines.append(f"Показано 100 из {len(tasks)} задач. Уточните имя файла для поиска.")
        return "\n".join(lines)
    action = "Задача создана" if tool == "create_task" else "Статус изменён"
    return f"{action}. `{data['number']}` — {data['status']}."
