import base64
import os
import re
import subprocess

UID = re.compile(r"(?<![0-9])[0-9]{16}(?![0-9])")
FILENAME = re.compile(r"([^\s/\\<>\"':;,|!?()\[\]{}]+)[ \t]*\.[ \t]*([a-zA-Z0-9]{1,12})\b")


def extract_filenames(text):
    filenames = list(dict.fromkeys(
        f"{match[1]}.{match[2]}" for match in FILENAME.finditer(text) if UID.search(match[1])
    ))
    uids = list(dict.fromkeys(match[0] for name in filenames for match in UID.finditer(name)))
    return filenames, uids


def screenshot_text(files):
    texts = []
    for file in files:
        mime = file["content_type"].lower()
        if mime not in {"image/png", "image/jpeg"}:
            continue
        data = base64.b64decode(file["content_base64"])
        if not (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")):
            raise ValueError(f"Некорректный скриншот: {file['filename']}")
        try:
            result = subprocess.run(
                ["tesseract", "stdin", "stdout", "-l", os.getenv("OCR_LANG", "rus+eng")],
                input=data, capture_output=True, timeout=30, check=True,
            )
        except (subprocess.SubprocessError, OSError):
            raise RuntimeError(f"Не удалось распознать скриншот {file['filename']}.") from None
        text = result.stdout.decode("utf-8", errors="replace").strip()
        if text:
            texts.append(f"{file['filename']}:\n{text}")
    return "\n\n".join(texts)
