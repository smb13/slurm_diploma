import base64

import requests

from app.kaneo.backend import MAX_FILE_BYTES, MAX_FILES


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
