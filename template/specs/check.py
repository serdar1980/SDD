#!/usr/bin/env python3
"""Проверка формы specs/ и согласованности .sdd.toml.

Форма specs/ — раздел «Раскладка» в specs/README.adoc. Данные проекта —
.sdd.toml в корне. Скрипт видит форму, а не истину: соответствие
спецификации работе держится на её критериях приёмки.

Запуск из корня проекта:  python specs/check.py  (Windows: py -3 specs/check.py)
Код возврата: 0 — ошибок нет, 1 — есть ошибки, 2 — скрипт не может работать.
Требуется Python 3.11+ (tomllib).
"""

import argparse
import re
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:
    sys.exit("check.py: нужен Python 3.11 или новее (модуль tomllib)")

CONFIG = ".sdd.toml"
SPEC_DIR_RE = re.compile(r"^(\d{3})-[a-z0-9]+(?:-[a-z0-9]+)*$")
SPECS_FIXED = {"README.adoc", "constitution.adoc", "check.py", "rules", "_templates"}
STATUSES = {"draft", "implemented", "dropped"}
RESULTS_RE = re.compile(r"^==\s+Результаты\s*$")

ENUMS = {
    ("repo", "vcs"): {"git", "none"},
    ("repo", "host"): {"github", "gitlab", "other", ""},
    ("tracker", "system"): {"github-issues", "gitlab-issues", "jira", "none"},
    ("policy", "agent_vcs"): {"forbidden", "allowed"},
    ("policy", "agent_publish"): {"forbidden", "allowed"},
}

# Разделы .sdd.toml, которые требует профиль каждого известного вида.
PROFILE_SECTIONS = {
    "software": ["stack", "commands", "ci"],
    "docs": ["document"],
    "research": ["research"],
    "ops": ["process"],
}

# Подключаемый раздел → обязательные поля его данных в .sdd.toml.
EXTRA_RULE_FIELDS = {
    "state_rule.md": ("state", ["storage", "schema_version", "recoverable"]),
    "releases_rule.md": ("release", ["tag_format", "tag_branch", "version_source", "notes_file"]),
}


class Report:
    def __init__(self):
        self.errors = []
        self.warnings = []

    def error(self, where, msg):
        self.errors.append(f"{where}: {msg}")

    def warn(self, where, msg):
        self.warnings.append(f"{where}: {msg}")


def get(cfg, section, key, default=""):
    value = cfg.get(section, {})
    return value.get(key, default) if isinstance(value, dict) else default


def check_config(root, rep):
    """Проверяет .sdd.toml; возвращает разобранные данные или None."""
    path = root / CONFIG
    if not path.is_file():
        rep.error(CONFIG, "файл не найден")
        return None
    try:
        cfg = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        rep.error(CONFIG, f"не разбирается как TOML: {e}")
        return None

    for key in ("name", "kind", "language"):
        if not get(cfg, "project", key):
            rep.error(CONFIG, f"[project] {key} не задан")

    for (section, key), allowed in ENUMS.items():
        value = get(cfg, section, key)
        if value not in allowed:
            shown = " | ".join(sorted(v or '""' for v in allowed))
            rep.error(CONFIG, f"[{section}] {key} = {value!r}: допустимо {shown}")

    kind = get(cfg, "project", "kind")
    if kind:
        profile = root / "specs" / "rules" / f"profile_{kind}.md"
        if not profile.is_file():
            rep.error(CONFIG, f"[project] kind = {kind!r}: нет профиля {profile.relative_to(root).as_posix()}")
        for section in PROFILE_SECTIONS.get(kind, []):
            if section not in cfg:
                rep.error(CONFIG, f"нет раздела [{section}], нужного профилю {kind}")

    vcs = get(cfg, "repo", "vcs")
    if vcs == "none" and get(cfg, "repo", "host"):
        rep.warn(CONFIG, '[repo] host задан при vcs = "none"')
    if vcs == "git":
        branch_format = get(cfg, "tracker", "branch_format")
        if "{slug}" not in branch_format:
            rep.error(CONFIG, "[tracker] branch_format не содержит {slug}")
        if get(cfg, "tracker", "system") != "none" and "{n}" not in branch_format:
            rep.warn(CONFIG, "[tracker] branch_format не содержит {n}, хотя трекер задан")
    if get(cfg, "tracker", "system") == "none" and not get(cfg, "tracker", "no_tracker_note"):
        rep.error(CONFIG, '[tracker] no_tracker_note не задан при system = "none": нечего писать в :issue:')

    for key in ("method", "evidence"):
        if not get(cfg, "verification", key):
            rep.warn(CONFIG, f"[verification] {key} не задан")

    extra = get(cfg, "rules", "extra", [])
    for rule in extra:
        if not (root / rule).is_file():
            rep.error(CONFIG, f"[rules] extra: нет файла {rule}")
    names = {Path(rule).name for rule in extra}
    for name, (section, keys) in EXTRA_RULE_FIELDS.items():
        if name not in names:
            continue
        for key in keys:
            if not get(cfg, section, key):
                rep.error(CONFIG, f"[{section}] {key} не задан, а {name} подключён")
    if "releases_rule.md" in names and not (
        get(cfg, "release", "release_workflow") or get(cfg, "release", "release_command")
    ):
        rep.error(CONFIG, "[release]: не задан ни release_workflow, ни release_command")

    for section, key in (("stack", "rules"), ("ci", "test_workflow"), ("policy", "secrets_example")):
        value = get(cfg, section, key)
        if value and not (root / value).is_file():
            rep.error(CONFIG, f"[{section}] {key}: нет файла {value}")
    if kind == "software" and not get(cfg, "stack", "rules"):
        rep.warn(CONFIG, "[stack] rules не задан: правил стека нет")

    return cfg


def spec_header(lines):
    """Шапка spec.adoc — строки до первой пустой."""
    header = []
    for line in lines:
        if not line.strip():
            break
        header.append(line)
    return header


def header_attr(header, name):
    prefix = f":{name}:"
    for line in header:
        if line.startswith(prefix):
            return line[len(prefix):].strip()
    return None


def check_specs(root, rep):
    specs = root / "specs"
    if not specs.is_dir():
        rep.error("specs/", "каталог не найден")
        return

    numbers = {}
    for entry in sorted(specs.iterdir()):
        where = f"specs/{entry.name}"
        if entry.name in SPECS_FIXED:
            continue
        match = SPEC_DIR_RE.match(entry.name)
        if not match or not entry.is_dir():
            rep.error(where, "лишняя запись: ожидается каталог NNN-слаг (три цифры, дефис, "
                             "строчные латинские буквы и цифры через дефис)")
            continue
        numbers.setdefault(match.group(1), []).append(entry.name)
        check_spec(entry, where, rep)

    for number, dirs in numbers.items():
        if len(dirs) > 1:
            rep.error("specs/", f"номер {number} у нескольких каталогов: {', '.join(dirs)}")


def check_spec(directory, where, rep):
    spec = directory / "spec.adoc"
    where = f"{where}/spec.adoc"
    if not spec.is_file():
        rep.error(where, "нет файла")
        return
    lines = spec.read_text(encoding="utf-8-sig").splitlines()
    header = spec_header(lines)

    status = header_attr(header, "status")
    if status is None:
        rep.error(where, "в шапке нет :status:")
    elif status not in STATUSES:
        rep.error(where, f":status: {status!r}: допустимо {' | '.join(sorted(STATUSES))}")

    issue = header_attr(header, "issue")
    if not issue:
        rep.error(where, "в шапке нет непустого :issue:")

    if status == "implemented" and not any(RESULTS_RE.match(line) for line in lines):
        rep.error(where, ":status: implemented, но нет раздела == Результаты")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent,
                        help="корень проекта (по умолчанию — родитель каталога specs/)")
    args = parser.parse_args()
    root = args.root.resolve()
    if not root.is_dir():
        print(f"check.py: нет каталога {root}", file=sys.stderr)
        return 2

    rep = Report()
    check_config(root, rep)
    check_specs(root, rep)

    for msg in rep.errors:
        print(f"ОШИБКА  {msg}")
    for msg in rep.warnings:
        print(f"ВНИМАНИЕ {msg}")
    print(f"Ошибок: {len(rep.errors)}, предупреждений: {len(rep.warnings)}")
    return 1 if rep.errors else 0


if __name__ == "__main__":
    # Консоль Windows и так пишет Юникод; в трубе (Git Bash, CI) по умолчанию
    # была бы кодировка ANSI, и кириллица превратилась бы в мусор.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
