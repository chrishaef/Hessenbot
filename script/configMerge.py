#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Configuration merge: additive update of config.ini from config.template.

Preserves all existing user values, comments, and custom keys. Only appends
missing sections/keys (with the template default value and its preceding
comment block). Also writes config_new.ini as a reference snapshot.
"""
from __future__ import annotations

import configparser
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

_SECTION_RE = re.compile(r"^\[([^\]\n]+)\]\s*(?:[;#].*)?$")
_KEY_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*=\s*(.*)$")
_SECRET_HINTS = (
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "token",
    "psk",
    "private_key",
    "web_password",
)


def _parser() -> configparser.ConfigParser:
    cfg = configparser.ConfigParser()
    cfg.optionxform = str  # preserve key case
    return cfg


def merge_configs(default_config_path: str, user_config_path: str, output_config_path: str) -> None:
    """Reference merge into config_new.ini (template base + user overrides)."""
    default_config = _parser()
    default_config.read(default_config_path, encoding="utf-8")

    user_config = _parser()
    user_config.read(user_config_path, encoding="utf-8")

    for section in user_config.sections():
        if not default_config.has_section(section):
            default_config.add_section(section)
        for key, value in user_config.items(section):
            default_config.set(section, key, value)

    with open(output_config_path, "w", encoding="utf-8") as f:
        default_config.write(f)


def backup_config(config_path: str, backup_path: str) -> None:
    """Copy config.ini to a backup path and harden to mode 600 (owner like source)."""
    shutil.copyfile(config_path, backup_path)
    try:
        from modules.config_backup_prune import harden_secret_file

        harden_secret_file(backup_path, ref_path=config_path)
    except Exception:
        try:
            os.chmod(backup_path, 0o600)
        except OSError:
            pass


def _is_secret_key(key: str) -> bool:
    low = key.lower()
    return any(h in low for h in _SECRET_HINTS)


def _log_value(key: str, value: str) -> str:
    if _is_secret_key(key):
        return "[redacted]"
    return value


def show_config_changes(user_config_path: str, merged_config_path: str) -> None:
    if not os.path.exists(merged_config_path) or os.path.getsize(merged_config_path) == 0:
        print(f"Error: {merged_config_path} is empty or missing!")
        return

    user_config = _parser()
    user_config.read(user_config_path, encoding="utf-8")
    user_dict = {s: dict(user_config.items(s)) for s in user_config.sections()}

    merged_config = _parser()
    merged_config.read(merged_config_path, encoding="utf-8")
    merged_dict = {s: dict(merged_config.items(s)) for s in merged_config.sections()}

    print("\n--- Changes in merged configuration ---")
    for section in merged_dict:
        if section not in user_dict:
            print(f"[{section}] (new section)")
            for k, v in merged_dict[section].items():
                print(f"  {k} = {_log_value(k, v)} (added)")
        else:
            for k, v in merged_dict[section].items():
                if k not in user_dict[section]:
                    print(f"[{section}] {k} = {_log_value(k, v)} (added)")
                elif user_dict[section][k] != v:
                    # Reference file may differ; we never rewrite existing user values.
                    print(
                        f"[{section}] {k}: user value kept "
                        f"(template default differs; not applied)"
                    )
    print("--- End of changes ---\n")


def _split_sections(text: str) -> Tuple[str, List[Tuple[str, str]]]:
    """Split INI text into (preamble, [(section_name, section_body), ...])."""
    lines = text.splitlines(keepends=True)
    preamble_parts: List[str] = []
    sections: List[Tuple[str, str]] = []
    current_name: Optional[str] = None
    current_body: List[str] = []

    def flush() -> None:
        nonlocal current_name, current_body
        if current_name is not None:
            sections.append((current_name, "".join(current_body)))
        current_name = None
        current_body = []

    for line in lines:
        m = _SECTION_RE.match(line.rstrip("\r\n"))
        if m:
            if current_name is None and not sections:
                # still in preamble until first section
                pass
            flush()
            current_name = m.group(1).strip()
            current_body = [line]
            continue
        if current_name is None:
            preamble_parts.append(line)
        else:
            current_body.append(line)
    flush()
    return "".join(preamble_parts), sections


def _keys_in_body(body: str) -> Dict[str, str]:
    """Map exact key spelling → raw value (may be empty)."""
    out: Dict[str, str] = {}
    for line in body.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or raw.startswith(";"):
            continue
        m = _KEY_RE.match(raw)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def _key_names_ci(body: str) -> set[str]:
    """Lowercased key names present in a section body (existence only)."""
    return {k.lower() for k in _keys_in_body(body)}


def _section_lookup(sections: List[Tuple[str, str]]) -> Dict[str, str]:
    """lower(section) → original section name (first wins)."""
    out: Dict[str, str] = {}
    for name, _body in sections:
        low = name.lower()
        if low not in out:
            out[low] = name
    return out


def _template_key_blocks(section_body: str) -> List[Tuple[str, str, str]]:
    """Return [(key, value, insert_block), ...] in template order.

    insert_block is the comment lines immediately above the key plus the key line,
    suitable for appending into an existing user section.
    """
    lines = section_body.splitlines(keepends=True)
    blocks: List[Tuple[str, str, str]] = []
    pending_comments: List[str] = []
    started = False  # skip the [section] header line

    for line in lines:
        if not started:
            started = True
            continue
        stripped = line.strip()
        if not stripped:
            # Blank line: comments after this belong to the next key only.
            pending_comments = []
            continue
        if stripped.startswith("#") or stripped.startswith(";"):
            pending_comments.append(line)
            continue
        m = _KEY_RE.match(stripped)
        if m:
            key = m.group(1)
            value = m.group(2)
            block = "".join(pending_comments) + line
            if not block.endswith("\n"):
                block += "\n"
            blocks.append((key, value, block))
            pending_comments = []
        else:
            pending_comments = []
    return blocks


def _full_template_section(section_name: str, section_body: str) -> str:
    """Full section text for appending a missing section (body already has header)."""
    text = section_body
    if not text.startswith("["):
        text = f"[{section_name}]\n" + text
    if text and not text.endswith("\n"):
        text += "\n"
    return text


def additive_merge_text(template_text: str, user_text: str) -> Tuple[str, List[str]]:
    """Add missing template keys/sections into user_text. Purely additive.

    Never rewrites existing user lines (values, empty values, comments, spacing,
    key/section spelling). Existence of keys/sections is case-insensitive so a
    differently cased template key does not duplicate or replace the user line.

    Returns (new_text, list of human log lines without secret values).
    """
    _tpl_preamble, tpl_sections = _split_sections(template_text)
    user_preamble, user_sections = _split_sections(user_text)
    user_map: Dict[str, str] = {name: body for name, body in user_sections}
    user_order = [name for name, _ in user_sections]
    user_sec_ci = _section_lookup(user_sections)
    log: List[str] = []

    # Start from exact user content pieces so comments/values stay untouched.
    new_sections: Dict[str, str] = {name: body for name, body in user_sections}

    for sec_name, sec_body in tpl_sections:
        existing_name = user_sec_ci.get(sec_name.lower())
        if existing_name is None:
            new_sections[sec_name] = _full_template_section(sec_name, sec_body)
            user_order.append(sec_name)
            user_sec_ci[sec_name.lower()] = sec_name
            log.append(f"[{sec_name}] (new section)")
            for key, value, _block in _template_key_blocks(sec_body):
                log.append(f"  {key} = {_log_value(key, value)} (added)")
            continue

        existing_ci = _key_names_ci(user_map[existing_name])
        missing_blocks: List[str] = []
        for key, value, block in _template_key_blocks(sec_body):
            if key.lower() in existing_ci:
                continue
            missing_blocks.append(block if block.endswith("\n") else block + "\n")
            existing_ci.add(key.lower())
            log.append(f"[{existing_name}] {key} = {_log_value(key, value)} (added)")

        if not missing_blocks:
            continue

        body = new_sections[existing_name]
        if body and not body.endswith("\n"):
            body += "\n"
        # Ensure a blank line before appended keys when the section does not end empty.
        if body.rstrip("\r\n") and not body.endswith("\n\n"):
            body += "\n"
        body += "".join(missing_blocks)
        new_sections[existing_name] = body

    parts = [user_preamble]
    if parts and parts[-1] and not parts[-1].endswith("\n") and user_order:
        parts[-1] += "\n"
    for name in user_order:
        body = new_sections[name]
        if body and not body.endswith("\n"):
            body += "\n"
        parts.append(body)
        if not body.endswith("\n"):
            parts.append("\n")
    # Preserve trailing newline style of original when possible
    result = "".join(parts)
    if user_text.endswith("\n") and not result.endswith("\n"):
        result += "\n"
    return result, log


def assert_user_content_preserved(user_text: str, merged_text: str) -> None:
    """Raise AssertionError unless every user section/preamble is kept verbatim as a prefix."""
    user_preamble, user_sections = _split_sections(user_text)
    out_preamble, out_sections = _split_sections(merged_text)
    if user_preamble != out_preamble:
        raise AssertionError("preamble was modified")
    out_map = {name: body for name, body in out_sections}
    out_names = [name for name, _ in out_sections]
    user_names = [name for name, _ in user_sections]
    if out_names[: len(user_names)] != user_names:
        raise AssertionError(
            f"user section order/names changed: {user_names!r} vs {out_names[:len(user_names)]!r}"
        )
    for name, body in user_sections:
        out_body = out_map[name]
        core = body.rstrip("\n")
        if not out_body.rstrip("\n").startswith(core):
            raise AssertionError(f"section [{name}] existing content was altered")



def atomic_write_utf8(path: str, content: str) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".config.ini.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def apply_additive_to_config_ini(
    template_path: str,
    user_config_path: str,
    *,
    backup_dir: Optional[str] = None,
) -> Tuple[bool, str, List[str]]:
    """Backup + additive merge into config.ini. On failure leave config.ini untouched.

    Returns (ok, message, change_log_lines).
    """
    if not os.path.isfile(template_path) or os.path.getsize(template_path) == 0:
        return False, f"Template missing or empty: {template_path}", []
    if not os.path.isfile(user_config_path):
        return False, f"User config missing: {user_config_path}", []

    try:
        with open(template_path, "r", encoding="utf-8") as fh:
            template_text = fh.read()
        with open(user_config_path, "r", encoding="utf-8") as fh:
            user_text = fh.read()
    except OSError as e:
        return False, f"Error reading configs: {e}", []

    try:
        new_text, changes = additive_merge_text(template_text, user_text)
    except Exception as e:
        return False, f"Error during configuration merge: {e}", []

    if new_text == user_text:
        return True, "Config already up to date (no keys added).", []

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    base_dir = backup_dir or os.path.dirname(os.path.abspath(user_config_path)) or "."
    backup_path = os.path.join(base_dir, f"config.ini.bak.{stamp}")
    try:
        backup_config(user_config_path, backup_path)
    except OSError as e:
        return False, f"Error backing up user config: {e}", []

    # Also refresh short name config.ini.bak for convenience (gitignored).
    try:
        backup_config(user_config_path, os.path.join(base_dir, "config.ini.bak"))
    except OSError:
        pass

    try:
        atomic_write_utf8(user_config_path, new_text)
    except OSError as e:
        return False, f"Error writing config.ini (left untouched): {e}", []

    # Retain last two backups per kind; never abort the merge on prune failure.
    try:
        from modules.config_backup_prune import prune_repo_config_backups

        prune_repo_config_backups(base_dir)
    except Exception:
        pass

    return True, f"Config.ini updated additively (backup: {os.path.basename(backup_path)}).", changes


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    root = os.getcwd()
    # Prefer repo root when invoked as python3 script/configMerge.py
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.abspath(os.path.join(script_dir, ".."))
    if os.path.isfile(os.path.join(candidate, "config.template")):
        root = candidate
        os.chdir(root)

    print(
        "Hessenbot: additive configuration merge "
        "(config.template → config.ini; config_new.ini reference)"
    )
    print("---------------------------------------------------------------")
    master_config_path = os.path.join(root, "config.template")
    user_config_path = os.path.join(root, "config.ini")
    output_config = os.path.join(root, "config_new.ini")

    if not os.path.exists(master_config_path) or os.path.getsize(master_config_path) == 0:
        print(f"Error: Master configuration file {master_config_path} is missing or empty.")
        print("Run from the Hessenbot repository root:")
        print("  python3 script/configMerge.py")
        return 1

    if not os.path.isfile(user_config_path):
        print(f"Error: {user_config_path} is missing.")
        return 1

    # Reference snapshot first (does not touch config.ini).
    try:
        merge_configs(master_config_path, user_config_path, output_config)
        print(f"Reference merge saved to {output_config}")
    except Exception as e:
        print(f"Error merging configuration reference: {e}")
        return 1

    ok, message, changes = apply_additive_to_config_ini(master_config_path, user_config_path)
    if not ok:
        print(f"Error during configuration merge: {message}")
        return 1

    print(message)
    if changes:
        print("\n--- Additive changes applied to config.ini ---")
        for line in changes:
            print(line)
        print("--- End of additive changes ---\n")
    else:
        show_config_changes(user_config_path, output_config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
