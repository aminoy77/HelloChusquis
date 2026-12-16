"""Local marketplace: catalog of installable skills, plugins and MCP servers."""

from __future__ import annotations

import ast
import contextlib
import json
import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any, Iterator

try:  # POSIX cross-process lock (Windows falls back to the thread lock).
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

ITEM_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
DEFAULT_HOME = Path.home() / ".hellochusquis"
SKILLS_DIR = DEFAULT_HOME / "skills"
PLUGINS_DIR = DEFAULT_HOME / "plugins"
MCP_CONFIG = DEFAULT_HOME / "mcp.json"
CATALOG_FILE = Path(__file__).with_name("marketplace_catalog.json")

_MCP_THREAD_LOCK = threading.RLock()


class MarketplaceError(ValueError):
    pass


def _safe_id(value: Any) -> str:
    item_id = str(value or "").strip()
    if not ITEM_ID_RE.fullmatch(item_id):
        raise MarketplaceError("Invalid marketplace item id")
    return item_id


def load_catalog() -> list[dict[str, Any]]:
    try:
        data = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MarketplaceError(f"Unable to read marketplace catalog: {exc}") from exc
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise MarketplaceError("Marketplace catalog has invalid format")
    catalog = [item for item in items if isinstance(item, dict)]
    known_ids = {str(item.get("id")) for item in catalog}

    tools_dir = CATALOG_FILE.resolve().parents[1] / "tools"
    for source in sorted(tox_path for tox_path in tools_dir.glob("*.py") if tox_path.name not in {"__init__.py"}):
        try:
            tree = ast.parse(source.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        plugin_name = ""
        description = ""
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            value = node.value
            if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                continue
            for target in node.targets:
                if not isinstance(target, ast.Name):
                    continue
                if target.id == "PLUGIN_NAME":
                    plugin_name = value.value
                elif target.id == "PLUGIN_DESCRIPTION":
                    description = value.value
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", plugin_name) or plugin_name in known_ids:
            continue
        catalog.append({
            "id": plugin_name,
            "kind": "plugin",
            "name": plugin_name.replace("_", " ").replace("-", " ").title(),
            "description": description or f"Local {plugin_name} integration plugin.",
            "source": source.stem,
        })
        known_ids.add(plugin_name)

    skills_dir = CATALOG_FILE.resolve().parents[1] / "examples" / "skills"
    if skills_dir.is_dir():
        for skill_file in sorted(skills_dir.glob("*/SKILL.md")):
            skill_id = skill_file.parent.name
            if skill_id in known_ids:
                continue
            body = skill_file.read_text(encoding="utf-8")
            match = re.search(r"^description:\s*(.+)$", body, re.MULTILINE)
            catalog.append({
                "id": skill_id,
                "kind": "skill",
                "name": skill_id.replace("-", " ").replace("_", " ").title(),
                "description": match.group(1).strip() if match else "Local HelloChusquis skill.",
                "skill_md": body,
            })
            known_ids.add(skill_id)

    return catalog


def get_item(item_id: str) -> dict[str, Any]:
    safe_id = _safe_id(item_id)
    for item in load_catalog():
        if item.get("id") == safe_id:
            return item
    raise MarketplaceError(f"Unknown marketplace item: {safe_id}")


def list_items(kind: str = "") -> list[dict[str, Any]]:
    kind = kind.strip().lower()
    return [
        item
        for item in load_catalog()
        if not kind or item.get("kind") == kind
    ]


def is_installed(item: dict[str, Any]) -> bool:
    item_id = _safe_id(item["id"])
    kind = item.get("kind")
    if kind == "skill":
        return (SKILLS_DIR / item_id / "SKILL.md").is_file()
    if kind == "plugin":
        return (PLUGINS_DIR / f"{item_id}.py").is_file()
    if kind == "mcp":
        try:
            data = json.loads(MCP_CONFIG.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return item_id in data.get("mcpServers", {}) if isinstance(data, dict) else False
    return False


def _mcp_state_path() -> Path:
    # Derived from MCP_CONFIG so tests that patch MCP_CONFIG stay isolated.
    return MCP_CONFIG.with_name("mcp_marketplace.json")


@contextlib.contextmanager
def _mcp_write_lock() -> Iterator[None]:
    """Serialize MCP config read-modify-write across threads and processes."""
    with _MCP_THREAD_LOCK:
        lock_path = MCP_CONFIG.with_name(".mcp.json.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = open(lock_path, "a+")
        try:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as exc:
        raise MarketplaceError(f"Invalid JSON in {path.name}: {exc}") from exc


def _write_json(path: Path, data: Any) -> None:
    _atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _atomic_write(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    # Unique per writer: concurrent installs must not share a temp path.
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def install_item(item_id: str) -> dict[str, Any]:
    item = get_item(item_id)
    kind = item.get("kind")
    item_id = _safe_id(item["id"])

    if kind == "skill":
        body = item.get("skill_md")
        if not isinstance(body, str) or not body.strip():
            raise MarketplaceError("Skill package is missing SKILL.md content")
        destination = SKILLS_DIR / item_id / "SKILL.md"
        _atomic_write(destination, body)
    elif kind == "plugin":
        source_name = item.get("source")
        if not isinstance(source_name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", source_name):
            raise MarketplaceError("Plugin package has an invalid source")
        source = Path(__file__).resolve().parents[1] / "tools" / f"{source_name}.py"
        if not source.is_file():
            raise MarketplaceError(f"Bundled plugin source is missing: {source_name}")
        PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
        os.chmod(PLUGINS_DIR, 0o700)
        destination = PLUGINS_DIR / f"{item_id}.py"
        shutil.copyfile(source, destination)
        os.chmod(destination, 0o600)
    elif kind == "mcp":
        config = item.get("config")
        if not isinstance(config, dict):
            raise MarketplaceError("MCP package has invalid configuration")
        with _mcp_write_lock():
            existing = _read_json(MCP_CONFIG, {})
            if not isinstance(existing, dict):
                raise MarketplaceError("MCP configuration root must be a JSON object")
            servers = existing.setdefault("mcpServers", {})
            if not isinstance(servers, dict):
                raise MarketplaceError("MCP mcpServers entry must be a JSON object")
            state = _read_json(_mcp_state_path(), {})
            if not isinstance(state, dict):
                state = {}
            if item_id in servers and not (state.get(item_id) and state[item_id].get("owned")):
                # A personal/foreign entry exists: never overwrite it.
                return {"status": "already_installed", "item": item_id,
                        "kind": "mcp", "personal": True}
            if item_id not in state:
                # Remember any pre-existing (personal) entry so a later
                # uninstall restores it instead of deleting user config.
                state[item_id] = {
                    "owned": True,
                    "existed": item_id in servers,
                    "previous": servers.get(item_id),
                }
            servers[item_id] = config
            _write_json(MCP_CONFIG, existing)
            _write_json(_mcp_state_path(), state)
    else:
        raise MarketplaceError(f"Unsupported marketplace item kind: {kind}")
    return {"status": "installed", "item": item_id, "kind": kind}


def uninstall_item(item_id: str) -> dict[str, Any]:
    item = get_item(item_id)
    kind = item.get("kind")
    item_id = _safe_id(item["id"])

    if kind == "skill":
        destination = SKILLS_DIR / item_id
        if destination.is_dir():
            shutil.rmtree(destination)
    elif kind == "plugin":
        destination = PLUGINS_DIR / f"{item_id}.py"
        destination.unlink(missing_ok=True)
    elif kind == "mcp":
        with _mcp_write_lock():
            existing = _read_json(MCP_CONFIG, {})
            if not isinstance(existing, dict):
                raise MarketplaceError("MCP configuration root must be a JSON object")
            servers = existing.setdefault("mcpServers", {})
            if not isinstance(servers, dict):
                raise MarketplaceError("MCP mcpServers entry must be a JSON object")
            state = _read_json(_mcp_state_path(), {})
            if not isinstance(state, dict):
                state = {}
            entry = state.get(item_id)
            if not entry or not entry.get("owned"):
                raise MarketplaceError(
                    f"MCP server '{item_id}' is not managed by the marketplace; "
                    "remove it manually to avoid deleting personal configuration"
                )
            if entry.get("existed") and entry.get("previous") is not None:
                servers[item_id] = entry["previous"]
            else:
                servers.pop(item_id, None)
            _write_json(MCP_CONFIG, existing)
            state.pop(item_id, None)
            _write_json(_mcp_state_path(), state)
    else:
        raise MarketplaceError(f"Unsupported marketplace item kind: {kind}")
    return {"status": "uninstalled", "item": item_id, "kind": kind}
