from html import escape
from urllib.error import URLError
from urllib.request import Request, urlopen


class UploadError(RuntimeError):
    pass


def stage_attachment(request_json, project_id, filename, content_type, content, public_api):
    path = f"/task/draft-upload/{project_id}"
    metadata = {
        "filename": filename,
        "contentType": content_type,
        "size": len(content),
        "surface": "description",
    }
    upload = request_json(path, metadata)
    try:
        request = Request(upload["uploadUrl"], data=content, headers=upload["headers"], method="PUT")
        with urlopen(request, timeout=60):
            pass
    except (URLError, OSError):
        raise UploadError("Не удалось загрузить файл в хранилище вложений Kaneo.") from None

    asset = request_json(f"{path}/finalize", {**metadata, "key": upload["key"]})
    url = f"{public_api}/asset/{asset['id']}"
    tag = (
        f'<kaneo-attachment url="{escape(url, quote=True)}" '
        f'filename="{escape(filename, quote=True)}" '
        f'mime-type="{escape(content_type, quote=True)}" size="{len(content)}" />'
    )
    return asset["id"], tag
