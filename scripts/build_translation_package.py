#!/usr/bin/env python3
"""Build the Path of the Ascended Japanese translation ZIP for MC 1.20.1."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import zipfile
from pathlib import Path

SOURCE = Path("PathOfTheAscended_Translation")
STAGE = Path("build/PathOfTheAscended_Japanese_Translation")
ARCHIVE = Path("PathOfTheAscended_Japanese_Translation.zip")
QUESTS_REL = Path("config/ftbquests/quests")
LANG_REL = QUESTS_REL / "lang/ja_jp.snbt"


def copy_tree_files(src: Path, destination: Path, *, skip_first: str | None = None) -> None:
    if not src.exists():
        raise FileNotFoundError(src)
    for item in src.rglob("*"):
        relative = item.relative_to(src)
        if skip_first and relative.parts and relative.parts[0] == skip_first:
            continue
        if item.is_file():
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def scan_value_end(text: str, start: int) -> int:
    """Return the exclusive end index of one SNBT value."""
    i = start
    while i < len(text) and text[i] in " \t":
        i += 1
    if i >= len(text):
        return i
    if text[i] == "[":
        depth = 0
        quoted = False
        escaped = False
        for j in range(i, len(text)):
            ch = text[j]
            if quoted:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    quoted = False
            else:
                if ch == '"':
                    quoted = True
                elif ch == "[":
                    depth += 1
                elif ch == "]":
                    depth -= 1
                    if depth == 0:
                        return j + 1
        raise ValueError("Unclosed SNBT list")
    if text[i] == '"':
        escaped = False
        for j in range(i + 1, len(text)):
            ch = text[j]
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                return j + 1
        raise ValueError("Unclosed SNBT string")
    newline = text.find("\n", i)
    return len(text) if newline < 0 else newline


def parse_lang_assignments(text: str) -> dict[str, str]:
    """Read chapter/quest/task text values from the newer FTB Quests lang SNBT."""
    output: dict[str, str] = {}
    pattern = re.compile(
        r"(?m)^\s*((?:chapter_group|chapter|quest|task)\.[0-9A-F]{16}\.[A-Za-z_]+):\s*"
    )
    for match in pattern.finditer(text):
        start = match.end()
        end = scan_value_end(text, start)
        output[match.group(1)] = text[start:end].strip()
    return output


def find_compounds(text: str) -> list[tuple[int, int]]:
    stack: list[int] = []
    spans: list[tuple[int, int]] = []
    quoted = False
    escaped = False
    for index, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        else:
            if char == '"':
                quoted = True
            elif char == "{":
                stack.append(index)
            elif char == "}":
                if not stack:
                    raise ValueError(f"Unmatched }} at character {index}")
                start = stack.pop()
                spans.append((start, index + 1))
    if quoted or stack:
        raise ValueError("Unclosed SNBT string or compound")
    return spans


def object_id_and_indent(chunk: str) -> tuple[str, str] | None:
    candidates: list[tuple[int, str, str]] = []
    for line in chunk.splitlines():
        match = re.match(r'^([ \t]*)id:\s*"([0-9A-F]{16})"\s*$', line)
        if match:
            candidates.append((len(match.group(1)), match.group(1), match.group(2)))
    if not candidates:
        return None
    shallowest = min(candidate[0] for candidate in candidates)
    for indent_length, indent, object_id in candidates:
        if indent_length == shallowest:
            return object_id, indent
    return None


def field_value_span(chunk: str, field: str, indent: str) -> tuple[int, int] | None:
    position = 0
    prefix = indent + field + ":"
    for line in chunk.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        if body.startswith(prefix) and (
            len(body) == len(prefix) or body[len(prefix)] in " \t"
        ):
            value_start = position + len(prefix)
            while value_start < position + len(body) and chunk[value_start] in " \t":
                value_start += 1
            return value_start, scan_value_end(chunk, value_start)
        position += len(line)
    return None


def patch_chapter(text: str, translations: dict[str, str]) -> tuple[str, set[str]]:
    edits: list[tuple[int, int, str]] = []
    used: set[str] = set()
    for start, end in find_compounds(text):
        chunk = text[start:end]
        info = object_id_and_indent(chunk)
        if not info:
            continue
        object_id, indent = info
        if f"chapter.{object_id}.title" in translations:
            kind = "chapter"
            fields = [("title", "title")]
        elif f"quest.{object_id}.title" in translations:
            kind = "quest"
            fields = [
                ("title", "title"),
                ("subtitle", "quest_subtitle"),
                ("description", "quest_desc"),
            ]
        elif f"task.{object_id}.title" in translations:
            kind = "task"
            fields = [("title", "title")]
        else:
            continue

        for snbt_field, translation_suffix in fields:
            key = f"{kind}.{object_id}.{translation_suffix}"
            if key not in translations:
                continue
            span = field_value_span(chunk, snbt_field, indent)
            if span is None:
                continue
            value_start, value_end = span
            edits.append((start + value_start, start + value_end, translations[key]))
            used.add(key)

    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text, used


def patch_chapter_groups(text: str, translations: dict[str, str]) -> tuple[str, set[str]]:
    used: set[str] = set()
    pattern = re.compile(
        r'\{\s*id:\s*"([0-9A-F]{16})"\s*,\s*title:\s*("(?:\\.|[^"\\])*")\s*\}'
    )

    def replace_group(match: re.Match[str]) -> str:
        object_id = match.group(1)
        key = f"chapter_group.{object_id}.title"
        if key not in translations:
            return match.group(0)
        used.add(key)
        original = match.group(0)
        start = match.start(2) - match.start()
        end = match.end(2) - match.start()
        return original[:start] + translations[key] + original[end:]

    return pattern.sub(replace_group, text), used


def check_snbt_delimiters(path: Path) -> None:
    text = path.read_text(encoding="utf-8-sig")
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[tuple[str, int]] = []
    quoted = False
    escaped = False
    for index, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char in "([{":
            stack.append((char, index))
        elif char in ")]}":
            if not stack or stack[-1][0] != pairs[char]:
                raise ValueError(f"Unbalanced SNBT delimiter in {path} at {index}")
            stack.pop()
    if quoted or stack:
        raise ValueError(f"Unclosed SNBT string/delimiter in {path}")


def main() -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True, exist_ok=True)

    # FTB Quests data for 1.20.1 is stored directly in the chapter files.
    config_src = SOURCE / QUESTS_REL
    copy_tree_files(config_src, STAGE / QUESTS_REL, skip_first="quests")
    lang_source = SOURCE / LANG_REL
    if not lang_source.is_file():
        raise FileNotFoundError(f"Missing Japanese FTB Quests source: {lang_source}")
    translations = parse_lang_assignments(lang_source.read_text(encoding="utf-8-sig"))
    if len(translations) < 4000:
        raise ValueError(f"Unexpectedly few FTB Quests translations: {len(translations)}")

    used: set[str] = set()
    chapter_dir = STAGE / QUESTS_REL / "chapters"
    for chapter_file in sorted(chapter_dir.glob("*.snbt")):
        original = chapter_file.read_text(encoding="utf-8-sig")
        localized, applied = patch_chapter(original, translations)
        chapter_file.write_text(localized, encoding="utf-8")
        used.update(applied)

    groups_file = STAGE / QUESTS_REL / "chapter_groups.snbt"
    groups_text, groups_applied = patch_chapter_groups(
        groups_file.read_text(encoding="utf-8-sig"), translations
    )
    groups_file.write_text(groups_text, encoding="utf-8")
    used.update(groups_applied)

    # Stock FTB Quests on 1.20.1 does not read the newer lang/*.snbt layout.
    unused_lang_file = STAGE / LANG_REL
    if unused_lang_file.exists():
        unused_lang_file.unlink()
        try:
            unused_lang_file.parent.rmdir()
        except OSError:
            pass

    # Patchouli external book files and KubeJS language resources.
    book_src = SOURCE / "patchouli_books/induran_codex"
    book_target = STAGE / "patchouli_books/induran_codex/book.json"
    book_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(book_src / "book.json", book_target)
    for locale in ("en_us", "ja_jp"):
        copy_tree_files(
            book_src / locale,
            STAGE / "patchouli_books/induran_codex" / locale,
            skip_first="en_us" if locale == "en_us" else None,
        )
    copy_tree_files(SOURCE / "kubejs", STAGE / "kubejs")

    readme = """Path of the Ascended 日本語翻訳パッケージ（Minecraft 1.20.1 修正版）

対象: Path of the Ascended: Next Gen 2.2.2.1 / Minecraft 1.20.1 Fabric

導入方法
1. MinecraftとCurseForgeを終了してください。
2. 対象インスタンスのワールドと config フォルダーをバックアップしてください。
3. このZIPの中身（config / kubejs / patchouli_books）を、対象インスタンスのルートフォルダーへ展開してください。
4. 同名ファイルの上書きを許可してください。
5. Minecraftを起動し、設定の「言語」を「日本語」にしてください。
6. クエストブックを閉じて開き直してください。

注意
- Minecraft 1.20.1版FTB Questsは、新しいバージョンの lang/ja_jp.snbt を標準では読み込みません。
  このパッケージでは、クエスト本文・説明・タスク名・章名・章グループ名を章ファイルへ直接反映しています。
- 日本語化の反映には、ゲームの言語設定を「日本語」にしてください。
- このZIPは翻訳リソースのみを含み、MOD本体は含みません。
- 全MODの画面・アイテム名を網羅するものではありません。対象はFTB Quests、Induran Codex、
  および収録したKubeJS/MOD言語リソースです。
- 上書き前に必ずバックアップしてください。
"""
    (STAGE / "README_日本語化導入.txt").write_text(readme, encoding="utf-8")

    files = sorted(path for path in STAGE.rglob("*") if path.is_file())
    json_files = [path for path in files if path.suffix.lower() == ".json"]
    snbt_files = [path for path in files if path.suffix.lower() == ".snbt"]
    for path in json_files:
        json.loads(path.read_text(encoding="utf-8"))
    for path in snbt_files:
        check_snbt_delimiters(path)

    chapters = list(chapter_dir.glob("*.snbt"))
    if len(chapters) != 20:
        raise ValueError(f"Expected 20 quest chapters, found {len(chapters)}")
    if not (STAGE / QUESTS_REL / "chapter_groups.snbt").is_file():
        raise FileNotFoundError("FTB Quests chapter_groups.snbt is missing")
    ja_codex = list((STAGE / "patchouli_books/induran_codex/ja_jp").rglob("*.json"))
    en_codex = list((STAGE / "patchouli_books/induran_codex/en_us").rglob("*.json"))
    if len(ja_codex) != 59 or len(en_codex) != 59:
        raise ValueError(f"Codex file count mismatch: ja_jp={len(ja_codex)}, en_us={len(en_codex)}")
    kube_lang = list((STAGE / "kubejs/assets").rglob("*.json"))
    if len(kube_lang) != 6:
        raise ValueError(f"Expected 6 KubeJS resource JSON files, found {len(kube_lang)}")

    needed = {
        key for key in translations
        if key.startswith(("chapter_group.", "chapter.", "quest.", "task."))
    }
    unapplied = needed - used
    if len(used) < 4000:
        raise ValueError(f"Too few FTB Quests translations were applied: {len(used)}")

    manifest = {
        "repository": "mirimuru/PathoftheAscended-translate",
        "commit": os.environ.get("GITHUB_SHA", "local-build"),
        "minecraft": "1.20.1",
        "modpack": "Path of the Ascended: Next Gen 2.2.2.1 (Fabric)",
        "files": len(files) + 1,
        "json_files": len(json_files) + 1,
        "snbt_files": len(snbt_files),
        "quest_chapters": len(chapters),
        "patchouli_ja_jp_files": len(ja_codex),
        "patchouli_en_us_files": len(en_codex),
        "kubejs_json_files": len(kube_lang),
        "ftbquests_translation_mode": "inline SNBT for Minecraft 1.20.1",
        "ftbquests_translated_fields": len(used),
        "ftbquests_unapplied_translation_keys": len(unapplied),
        "checks": "JSON parse, SNBT delimiter/string check, expected directory/file counts, FTB Quests inline localization",
    }
    manifest_path = STAGE / "MANIFEST.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    json.loads(manifest_path.read_text(encoding="utf-8"))

    ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(
        ARCHIVE, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as output_zip:
        for path in sorted(path for path in STAGE.rglob("*") if path.is_file()):
            output_zip.write(path, path.relative_to(STAGE).as_posix())

    with zipfile.ZipFile(ARCHIVE, "r") as output_zip:
        bad_member = output_zip.testzip()
        if bad_member:
            raise ValueError(f"ZIP integrity failure: {bad_member}")
        names = output_zip.namelist()
        if len(names) != len([path for path in STAGE.rglob("*") if path.is_file()]):
            raise ValueError("ZIP member count mismatch")
        if str(LANG_REL).replace("\\", "/") in names:
            raise ValueError("Unsupported FTB Quests lang SNBT was left in the package")

    digest = hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()
    print(json.dumps({**manifest, "archive": str(ARCHIVE), "bytes": ARCHIVE.stat().st_size, "sha256": digest}, ensure_ascii=False))


if __name__ == "__main__":
    main()
