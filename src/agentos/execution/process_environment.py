"""Environment allowlist shared by local helper processes."""
import os


def helper_environment() -> dict[str, str]:
    """Pass only ordinary OS and runtime location settings to a helper process."""
    permitted = {"systemroot", "windir", "path", "pathext", "temp", "tmp", "localappdata",
                 "appdata", "userprofile", "homedrive", "homepath", "programfiles",
                 "programfiles(x86)", "programw6432", "processor_architecture",
                 "number_of_processors", "comspec", "home", "lang", "lc_all"}
    return {key: value for key, value in os.environ.items() if key.lower() in permitted}
