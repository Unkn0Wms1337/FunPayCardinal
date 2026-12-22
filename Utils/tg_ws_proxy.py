"""
Интеграция локального MTProto-прокси tg-ws-proxy от Flowseal.

Мастер первичной настройки находит (или запускает) TgWsProxy, читает
host / port / secret из его config.json и формирует ссылку tg://proxy.
Сам FunPayCardinal использует Telegram Bot API по HTTPS и MTProto-прокси
не применяет — он нужен для Telegram Desktop.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from configparser import ConfigParser
from pathlib import Path

from colorama import Fore, Style

APP_NAME = "TgWsProxy"
PORTABLE_DIR_NAME = "TgWsProxy_data"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 1443
RELEASES_URL = "https://github.com/Flowseal/tg-ws-proxy/releases"

_EXE_NAMES = (
    "TgWsProxy_windows.exe",
    "TgWsProxy_windows_arm64.exe",
    "TgWsProxy_windows_7_64bit.exe",
    "TgWsProxy_windows_7_32bit.exe",
    "TgWsProxy.exe",
    "tg-ws-proxy.exe",
    "TgWsProxy",
    "tg-ws-proxy",
)


def _standard_app_dirs() -> list[Path]:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        return [Path(base) / APP_NAME] if base else []
    if sys.platform == "darwin":
        return [Path.home() / "Library" / "Application Support" / APP_NAME]
    base = os.environ.get("XDG_CONFIG_HOME")
    return [(Path(base) if base else Path.home() / ".config") / APP_NAME]


def _exe_search_dirs() -> list[Path]:
    dirs: list[Path] = []

    def add(path: Path | str) -> None:
        try:
            path = Path(path).expanduser()
        except (OSError, RuntimeError):
            return
        if path.is_dir() and path not in dirs:
            dirs.append(path)

    cwd = Path.cwd()
    add(cwd)
    add(cwd / "tg-ws-proxy")
    add(cwd / "bin")
    add(cwd / "tools")

    home = Path.home()
    add(home / "Downloads")
    add(home / "Desktop")
    add(home)

    if sys.platform == "win32":
        for env_name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
            base = os.environ.get(env_name)
            if base:
                add(Path(base) / "Programs" / APP_NAME)
                add(Path(base) / APP_NAME)

    return dirs


def find_tg_ws_proxy_exe_in_dir(directory: Path | str) -> Path | None:
    try:
        directory = Path(directory).expanduser()
    except (OSError, RuntimeError):
        return None
    if not directory.is_dir():
        return None

    for name in _EXE_NAMES:
        candidate = directory / name
        if candidate.is_file():
            return candidate

    for pattern in ("TgWsProxy_windows*.exe", "TgWsProxy*.exe", "TgWsProxy*.bin"):
        matches = sorted(p for p in directory.glob(pattern) if p.is_file())
        if matches:
            return matches[0]
    return None


def find_tg_ws_proxy_exe() -> Path | None:
    for directory in _exe_search_dirs():
        exe = find_tg_ws_proxy_exe_in_dir(directory)
        if exe:
            return exe
    return None


def find_tg_ws_proxy_config_paths(exe_path: Path | str | None = None) -> list[Path]:
    paths: list[Path] = []

    def add(path: Path | str | None) -> None:
        if not path:
            return
        try:
            path = Path(path).expanduser()
        except (OSError, RuntimeError):
            return
        if path not in paths:
            paths.append(path)

    if exe_path:
        try:
            exe_path = Path(exe_path).expanduser()
            add((exe_path if exe_path.is_dir() else exe_path.parent) / PORTABLE_DIR_NAME / "config.json")
        except (OSError, RuntimeError):
            pass

    for directory in _exe_search_dirs():
        add(directory / PORTABLE_DIR_NAME / "config.json")
        exe = find_tg_ws_proxy_exe_in_dir(directory)
        if exe:
            add(exe.parent / PORTABLE_DIR_NAME / "config.json")

    for directory in _standard_app_dirs():
        add(directory / "config.json")

    return paths


def load_tg_ws_proxy_config(config_path: Path | str) -> dict:
    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    host = str(data.get("host") or DEFAULT_HOST).strip()
    port = int(data.get("port") or DEFAULT_PORT)
    if not 0 < port <= 65535:
        raise ValueError(f"Некорректный порт в config.json: {port}")

    secret = str(data.get("secret") or "").strip().lower()
    if len(secret) == 34 and secret.startswith("dd"):
        secret = secret[2:]
    if len(secret) != 32 or any(c not in "0123456789abcdef" for c in secret):
        raise ValueError("В config.json нет корректного 32-символьного hex-секрета")

    return {
        "host": host,
        "port": port,
        "secret": secret,
        "config_path": str(config_path),
    }


def _find_first_valid_config(paths: list[Path]) -> tuple[dict | None, Path | None]:
    for path in paths:
        if not path.is_file():
            continue
        try:
            return load_tg_ws_proxy_config(path), path
        except Exception:
            continue
    return None, None


def _connect_host(host: str) -> str:
    if host in ("0.0.0.0", "::", "[::]", ""):
        return "127.0.0.1"
    return host


def is_tg_ws_proxy_running(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((_connect_host(host), port), timeout=timeout):
            return True
    except OSError:
        return False


def build_tg_proxy_link(host: str, port: int, secret: str) -> str:
    link_host = _connect_host(host)
    secret = secret.strip().lower()
    if secret.startswith("dd"):
        secret = secret[2:]
    return f"tg://proxy?server={link_host}&port={port}&secret=dd{secret}"


def _spawn_tg_ws_proxy(exe_path: Path) -> subprocess.Popen:
    kwargs = {
        "cwd": str(exe_path.parent),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        creationflags = 0
        creationflags |= getattr(subprocess, "DETACHED_PROCESS", 0)
        creationflags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        kwargs["creationflags"] = creationflags
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen([str(exe_path)], **kwargs)


def ensure_tg_ws_proxy_running(
        exe_path: Path | str | None = None,
        config_path: Path | str | None = None,
        timeout: float = 12.0,
) -> dict | None:
    """
    Убеждается, что tg-ws-proxy запущен, и возвращает его настройки + ссылку.

    :return: dict с host/port/secret/config_path/exe_path/link/started или None.
    """
    exe: Path | None = None
    if exe_path:
        candidate = Path(exe_path).expanduser()
        if candidate.is_file():
            exe = candidate
        elif candidate.is_dir():
            exe = find_tg_ws_proxy_exe_in_dir(candidate)
    if exe is None:
        exe = find_tg_ws_proxy_exe()

    candidate_paths: list[Path] = []
    if config_path:
        candidate_paths.append(Path(config_path).expanduser())
    if exe:
        candidate_paths.append(exe.parent / PORTABLE_DIR_NAME / "config.json")
    candidate_paths.extend(find_tg_ws_proxy_config_paths(exe))

    settings, found_config = _find_first_valid_config(candidate_paths)

    if settings and is_tg_ws_proxy_running(settings["host"], settings["port"]):
        return {
            **settings,
            "exe_path": str(exe) if exe else "",
            "link": build_tg_proxy_link(settings["host"], settings["port"], settings["secret"]),
            "started": False,
        }

    if not exe:
        return None

    proc = _spawn_tg_ws_proxy(exe)
    deadline = time.time() + max(1.0, timeout)

    while time.time() < deadline:
        if found_config is None:
            current_paths = []
            if config_path:
                current_paths.append(Path(config_path).expanduser())
            current_paths.append(exe.parent / PORTABLE_DIR_NAME / "config.json")
            current_paths.extend(find_tg_ws_proxy_config_paths(exe))
            settings, found_config = _find_first_valid_config(current_paths)
        elif found_config.is_file():
            try:
                settings = load_tg_ws_proxy_config(found_config)
            except Exception:
                settings = None

        if settings and is_tg_ws_proxy_running(settings["host"], settings["port"]):
            return {
                **settings,
                "exe_path": str(exe),
                "link": build_tg_proxy_link(settings["host"], settings["port"], settings["secret"]),
                "started": True,
            }

        if proc.poll() is not None:
            # Процесс мог сразу завершиться, если прокси уже был запущен другим способом.
            if settings and is_tg_ws_proxy_running(settings["host"], settings["port"]):
                return {
                    **settings,
                    "exe_path": str(exe),
                    "link": build_tg_proxy_link(settings["host"], settings["port"], settings["secret"]),
                    "started": False,
                }
            break

        time.sleep(0.3)

    return None


def ensure_tg_ws_proxy_from_config(main_config: ConfigParser) -> dict | None:
    """Автозапуск tg-ws-proxy по сохранённым в _main.cfg настройкам."""
    if "TgWsProxy" not in main_config.sections():
        return None
    section = main_config["TgWsProxy"]
    if section.get("enable", "0").strip().lower() not in ("1", "true", "yes", "on"):
        return None

    exe_path = section.get("exePath", "").strip() or None
    config_path = section.get("configPath", "").strip() or None
    try:
        return ensure_tg_ws_proxy_running(exe_path=exe_path, config_path=config_path, timeout=10.0)
    except Exception:
        return None


def _prompt_exe_path(default_path: Path | None = None) -> Path | None:
    while True:
        hint = f" (Enter — {default_path})" if default_path else " (Enter — пропустить)"
        print(f"\n{Fore.MAGENTA}{Style.BRIGHT}┌── {Fore.CYAN}"
              f"Скачай TgWsProxy для Windows из {RELEASES_URL} и укажи путь к exe-файлу"
              f"{hint}:{Style.RESET_ALL}")
        raw = input(f"{Fore.MAGENTA}{Style.BRIGHT}└───> {Style.RESET_ALL}").strip().strip('"').strip("'")
        if not raw:
            return default_path
        candidate = Path(raw).expanduser()
        if candidate.is_dir():
            candidate = find_tg_ws_proxy_exe_in_dir(candidate)
        if candidate and candidate.is_file():
            return candidate
        print(f"\n{Fore.CYAN}{Style.BRIGHT}Файл не найден. Попробуй ещё раз! {Fore.RED}\\(!!˚0˚)/{Style.RESET_ALL}")


def setup_tg_ws_proxy_wizard(timeout: float = 15.0) -> dict | None:
    """
    Мастер настройки MTProto-прокси tg-ws-proxy на первом запуске.
    Возвращает настройки прокси или None, если пользователь пропустил шаг.
    """
    print(f"\n{Fore.MAGENTA}{Style.BRIGHT}┌── {Fore.CYAN}"
          f"Вместо IPv4-прокси для Telegram настроим локальный MTProto-прокси "
          f"tg-ws-proxy от Flowseal."
          f"\n{Fore.MAGENTA}{Style.BRIGHT}├── {Fore.CYAN}"
          f"Он работает на твоём ПК и нужен для Telegram Desktop. "
          f"Если он тебе не нужен — просто нажми Enter. "
          f"{Fore.RED}(* ^ ω ^){Style.RESET_ALL}")

    detected_exe = find_tg_ws_proxy_exe()
    existing_settings, existing_config = _find_first_valid_config(find_tg_ws_proxy_config_paths(detected_exe))
    if existing_settings and is_tg_ws_proxy_running(existing_settings["host"], existing_settings["port"]):
        link = build_tg_proxy_link(existing_settings["host"], existing_settings["port"], existing_settings["secret"])
        print(f"\n{Fore.CYAN}MTProto-прокси tg-ws уже запущен.{Style.RESET_ALL}")
        print(f"{Fore.CYAN}Ссылка для Telegram Desktop:{Style.RESET_ALL}\n{Fore.GREEN}{Style.BRIGHT}{link}{Style.RESET_ALL}")
        return {
            **existing_settings,
            "exe_path": str(detected_exe) if detected_exe else "",
            "link": link,
            "started": False,
        }

    exe = detected_exe
    if exe is None and existing_config is None:
        exe = _prompt_exe_path(None)
        if exe is None:
            print(f"\n{Fore.CYAN}Пропускаю настройку MTProto-прокси tg-ws.{Style.RESET_ALL}")
            return None
    elif exe is None:
        # Конфиг есть, но прокси не запущен и exe не найден — просим путь.
        exe = _prompt_exe_path(None)
        if exe is None:
            print(f"\n{Fore.CYAN}Пропускаю настройку MTProto-прокси tg-ws.{Style.RESET_ALL}")
            return None

    while True:
        try:
            if not exe.is_file():
                raise FileNotFoundError(f"Файл не найден: {exe}")
            result = ensure_tg_ws_proxy_running(
                exe_path=exe,
                config_path=existing_config if existing_config else None,
                timeout=timeout,
            )
            if not result:
                raise RuntimeError("прокси не запустился или не открыл порт вовремя")
            print(f"\n{Fore.CYAN}MTProto-прокси tg-ws запущен! {Fore.GREEN}ʘ>ʘ{Style.RESET_ALL}")
            print(f"{Fore.CYAN}Ссылка для Telegram Desktop:{Style.RESET_ALL}")
            print(f"{Fore.GREEN}{Style.BRIGHT}{result['link']}{Style.RESET_ALL}")
            print(f"{Fore.CYAN}Открой её в Telegram Desktop (Настройки → Продвинутые настройки → "
                  f"Тип подключения → Прокси) или просто нажми на ссылку.{Style.RESET_ALL}")
            print(f"{Fore.CYAN}Сам FunPayCardinal обращается к Telegram Bot API напрямую, "
                  f"без этого MTProto-прокси.{Style.RESET_ALL}")
            return result
        except Exception as ex:
            print(f"\n{Fore.CYAN}Не удалось запустить tg-ws-proxy: {ex}{Style.RESET_ALL}")
            new_exe = _prompt_exe_path(None)
            if new_exe is None:
                print(f"\n{Fore.CYAN}Пропускаю настройку MTProto-прокси tg-ws.{Style.RESET_ALL}")
                return None
            exe = new_exe
