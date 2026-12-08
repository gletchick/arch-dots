"""Install portable Codex roles and append instructions without replacing user rules."""
import json
import mmap
from pathlib import Path
import os
import subprocess
import tempfile
import tomllib
import tomlkit

ROLES = ('explorer', 'reviewer', 'tester', 'researcher')
MODEL = 'gpt-6-luna'
MARKER = '<!-- arch-dots: delegation -->'


def atomic(path, content, expected):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError(f'Symbolic link refused: {path.name}')
    old = path.read_bytes() if path.exists() else None
    if old != expected:
        raise ValueError(f'File changed during setup: {path.name}')
    if old == content:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
            os.chmod(temporary, (path.stat().st_mode & 0o777) if old is not None else 0o600)
            # Refuse to overwrite edits made while setup prepared its result.
            if (path.read_bytes() if path.exists() else None) != old:
                raise ValueError(f'File changed during setup: {path.name}')
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def static_catalog(codex, home):
    """Inspect installed files only: no CLI, inference, MCP or network calls."""
    binary = Path(codex).resolve()
    metadata = binary.parent.parent/'codex-package.json'
    version = json.loads(metadata.read_text()).get('version') if metadata.exists() else 'unknown'
    fields = ('max_concurrent_threads_per_session', 'default_subagent_model',
              'default_subagent_reasoning_effort')
    with binary.open('rb') as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        missing = [field for field in fields if data.find(field.encode()) < 0]
    if missing:
        raise ValueError('Установленный Codex не содержит требуемых полей agents; конфигурация не изменена')
    cache = home/'models_cache.json'
    if not cache.is_file():
        raise ValueError('Нет локального каталога моделей; доступность Luna нельзя проверить статически')
    print(f'[codex-setup] Статическая проверка Codex {version}: поля agents обнаружены', flush=True)
    return json.loads(cache.read_text())


def configure_mcp_local(home, defaults):
    """Append missing global MCP records; never contact or start the servers."""
    path = home/'config.toml'
    original = path.read_bytes() if path.exists() else None
    document = tomlkit.parse(original.decode() if original is not None else '')
    servers = document.setdefault('mcp_servers', tomlkit.table())
    for name, arguments in defaults:
        url = arguments[1]
        if name in servers or any(str(server.get('url', '')).rstrip('/') == url.rstrip('/')
                                  for server in servers.values()):
            print(f'[codex-setup] {name}: существующая запись сохранена', flush=True)
            continue
        record = tomlkit.table()
        record['url'] = url
        record['required'] = False
        servers[name] = record
        print(f'[codex-setup] {name}: подготовлена локальная регистрация', flush=True)
    updated = tomlkit.dumps(document).encode()
    tomllib.loads(updated.decode())
    atomic(path, updated, original)
    print('[codex-setup] Локальные MCP-записи сохранены; серверы и OAuth не запускались', flush=True)


def configure_agents(codex, home, assets, cwd, env, catalog=None):
    # The CLI's own catalog validates supported slugs/effort; it is not proof
    # of account entitlement or of a successful inference request.
    if catalog is None:
        result = subprocess.run([codex, 'debug', 'models', '--bundled'], cwd=cwd, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15, check=True)
        catalog = json.loads(result.stdout)
    models = catalog if isinstance(catalog, list) else catalog['models']
    selected = next((row for row in models if row.get('slug') == MODEL and row.get('visibility') == 'list'), None)
    if not selected or 'low' not in {row['effort'] for row in selected.get('supported_reasoning_levels', [])}:
        raise ValueError('GPT-6-Luna/low отсутствует в каталоге установленного CLI; настройки не изменены')
    path = home/'config.toml'
    original_bytes = path.read_bytes() if path.exists() else None
    original = original_bytes.decode() if original_bytes is not None else ''
    document = tomlkit.parse(original)
    agents = document.setdefault('agents', tomlkit.table())
    agents.pop('max_threads', None)  # Alias of the canonical key cannot coexist.
    agents['max_concurrent_threads_per_session'] = 3
    agents['default_subagent_model'] = MODEL
    agents['default_subagent_reasoning_effort'] = 'low'
    if 'enabled' not in agents:
        agents['enabled'] = True
    features = document.get('features', {})
    v2 = features.get('multi_agent_v2')
    if isinstance(v2, dict) and 'max_concurrent_threads_per_session' in v2:
        v2['max_concurrent_threads_per_session'] = 4  # Includes parent, unlike agents.*.
    updated = tomlkit.dumps(document)
    tomllib.loads(updated)  # Validate the resulting TOML before touching files.
    if (path.read_bytes() if path.exists() else None) != original_bytes:
        raise ValueError('config.toml изменён другим процессом; повторите setup')
    atomic(path, updated.encode(), original_bytes)
    for role in ROLES:
        target = home/'agents'/(role+'.toml')
        if target.exists() or target.is_symlink() or role in agents:
            continue  # Preserve user/synchronized role definitions.
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            with target.open('xb') as file:
                file.write((assets/'agents'/(role+'.toml')).read_bytes())
        except FileExistsError:
            pass
    instructions = home/'AGENTS.md'
    old_bytes = instructions.read_bytes() if instructions.exists() else None
    old = old_bytes.decode() if old_bytes is not None else ''
    if MARKER not in old:
        snippet = (assets/'instructions.md').read_text()
        atomic(instructions, (old+('\n\n' if old and not old.endswith('\n\n') else '')+snippet).encode(), old_bytes)
    print('[codex-setup] Дочерние агенты: GPT-6-Luna/low, максимум 3; роли и инструкции установлены', flush=True)
    print('[codex-setup] Каталог модели проверен; доступ аккаунта требует рабочего запроса. Инструкции/роли передаются codex-sync, config.toml не передаётся', flush=True)
