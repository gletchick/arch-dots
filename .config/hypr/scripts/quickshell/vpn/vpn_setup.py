#!/usr/bin/python3
"""Import a deliberately restricted AmneziaWG config and install VPN integration."""
import base64
import configparser
import ipaddress
import os
import pwd
import re
import stat
import subprocess
import sys
from pathlib import Path

DEST = Path('/etc/amnezia/amneziawg/awg0.conf')
LIB = Path('/usr/local/libexec/quickshell-vpn-split.py')
TEMPLATE = Path('/usr/local/libexec/quickshell-vpn-split.service.template')

class SetupError(Exception):
    pass

def fail(message):
    raise SetupError(message)

def validate(text):
    cfg = configparser.ConfigParser(interpolation=None, strict=True, delimiters=('=',), inline_comment_prefixes=('#',))
    cfg.optionxform = str
    try:
        cfg.read_string(text)
    except (configparser.Error, ValueError):
        fail('Не удалось прочитать конфигурацию .conf.')
    if cfg.sections() != ['Interface', 'Peer'] or cfg.defaults():
        fail('Нужны секции [Interface] и один [Peer].')
    allowed = {'Interface': {'PrivateKey', 'Address', 'DNS', 'MTU', 'Jc', 'Jmin', 'Jmax', 'S1', 'S2', 'S3', 'S4', 'H1', 'H2', 'H3', 'H4'}, 'Peer': {'PublicKey', 'PresharedKey', 'AllowedIPs', 'Endpoint', 'PersistentKeepalive'}}
    for section in cfg.sections():
        for key, value in cfg[section].items():
            if key not in allowed[section]:
                fail('Неподдерживаемый параметр в конфиге: ' + key[:40])
            if not value or len(value) > 1024 or not re.fullmatch(r'[A-Za-z0-9_.,:/=+%\[\] -]+', value):
                fail('Недопустимое значение параметра ' + key)
            if key in {'PrivateKey', 'PublicKey', 'PresharedKey'}:
                try:
                    if len(base64.b64decode(value, validate=True)) != 32: raise ValueError()
                except ValueError:
                    fail('Некорректный ключ в параметре ' + key)
            elif key in {'Address', 'AllowedIPs'}:
                try:
                    values = [ipaddress.ip_interface(x.strip()) if key == 'Address' else ipaddress.ip_network(x.strip(), strict=False) for x in value.split(',')]
                except ValueError:
                    fail('Некорректный адрес в параметре ' + key)
                if key == 'AllowedIPs' and values != [ipaddress.ip_network('0.0.0.0/0')]:
                    fail('Для выборочной маршрутизации нужен только AllowedIPs = 0.0.0.0/0; IPv6 не поддерживается.')
            elif key == 'DNS':
                try:
                    for x in value.split(','): ipaddress.ip_address(x.strip())
                except ValueError:
                    fail('DNS должен содержать IP-адреса.')
            elif key == 'Endpoint':
                if not re.fullmatch(r'(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\]):[0-9]{1,5}', value) or not 1 <= int(value.rsplit(':', 1)[1]) <= 65535:
                    fail('Некорректный Endpoint.')
            elif key not in {'PrivateKey', 'PublicKey', 'PresharedKey'}:
                if not re.fullmatch(r'[0-9]+(?:-[0-9]+)?', value):
                    fail('Некорректное числовое значение ' + key)
    if not {'PrivateKey', 'Address'} <= set(cfg['Interface']) or not {'PublicKey', 'AllowedIPs', 'Endpoint'} <= set(cfg['Peer']):
        fail('В конфигурации не хватает обязательных параметров.')
    # Do not change the system DNS for unrelated applications.
    cfg['Interface'].pop('DNS', None)
    return ''.join('[' + section + ']\n' + ''.join(k + ' = ' + v + '\n' for k, v in cfg[section].items()) + '\n' for section in cfg.sections())

def run(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def write_new(path, data, mode):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'w') as stream:
        stream.write(data)

def main():
    if os.geteuid() != 0 or len(sys.argv) != 2 or not os.environ.get('PKEXEC_UID', '').isdigit():
        fail('Запускайте настройку через окно VPN.')
    uid = int(os.environ['PKEXEC_UID'])
    if uid == 0: fail('Требуется обычный пользователь.')
    user = pwd.getpwuid(uid)
    if not re.fullmatch(r'[a-z_][a-z0-9_-]*', user.pw_name): fail('Неподдерживаемое имя пользователя.')
    if DEST.exists() or DEST.is_symlink(): fail('Конфигурация awg0 уже существует; она не изменена.')
    if subprocess.run(['/usr/bin/ip', 'link', 'show', 'awg0'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        fail('Интерфейс awg0 уже используется.')
    for path in ('/usr/bin/awg-quick', '/usr/bin/awg', '/usr/bin/systemctl', '/usr/sbin/visudo', str(LIB), str(TEMPLATE)):
        if not os.path.isfile(path): fail('Не установлен необходимый компонент: ' + os.path.basename(path))
    for path in (LIB, TEMPLATE):
        info = path.stat()
        if info.st_uid != 0 or info.st_mode & 0o022: fail('Системный компонент имеет небезопасные права.')
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_size > 65536:
            fail('Выберите обычный файл конфигурации, принадлежащий вашему пользователю.')
        try: config = validate(stream.read(65537).decode('utf-8-sig'))
        except UnicodeError: fail('Конфигурация должна быть в кодировке UTF-8.')
    targets = [Path('/usr/local/bin/vpn-up'), Path('/usr/local/bin/vpn-down'), Path('/etc/systemd/system/quickshell-vpn-split.service'), Path('/etc/sudoers.d/quickshell-vpn-split')]
    if any(p.exists() or p.is_symlink() for p in targets):
        fail('Найдены существующие скрипты или служба VPN; автоматическая замена отключена.')
    config_path = str(Path(user.pw_dir) / '.config/quickshell-vpn-addresses.json')
    if any(c in config_path for c in '\n\r\x00%'): fail('Неподдерживаемый путь домашней папки.')
    template = TEMPLATE.read_text()
    if template.count('@USER_CONFIG@') != 1: fail('Ошибка шаблона службы.')
    unit = template.replace('@USER_CONFIG@', '"' + config_path.replace('\\', '\\\\').replace('"', '\\"') + '"')
    up = '#!/usr/bin/env bash\nset -e\n/usr/bin/awg-quick up awg0\n/usr/bin/systemctl start quickshell-vpn-split.service\n'
    down = '#!/usr/bin/env bash\nset -e\n/usr/bin/systemctl stop quickshell-vpn-split.service\n/usr/bin/awg-quick down awg0\n'
    sudoers = user.pw_name + ' ALL=(root) NOPASSWD: /usr/local/bin/vpn-up, /usr/local/bin/vpn-down\n'
    created = []
    try:
        DEST.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        for path, data, mode in [(DEST, config, 0o600), (targets[0], up, 0o755), (targets[1], down, 0o755), (targets[2], unit, 0o644), (targets[3], sudoers, 0o440)]:
            write_new(path, data, mode)
            created.append(path)
        run('/usr/sbin/visudo', '-cf', str(targets[3]))
        run('/usr/bin/systemctl', 'daemon-reload')
    except Exception:
        for path in reversed(created): path.unlink(missing_ok=True)
        subprocess.run(['/usr/bin/systemctl', 'daemon-reload'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        raise
    print('Готово. Добавьте адреса и включите VPN кнопкой на панели.')

if __name__ == '__main__':
    try: main()
    except SetupError as exc:
        print(str(exc), file=sys.stderr); sys.exit(1)
    except Exception:
        print('Не удалось завершить установку. Проверьте доступность компонентов и файла.', file=sys.stderr); sys.exit(1)
