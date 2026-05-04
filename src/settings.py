from .config import Settings, get_settings

def load_settings() -> Settings:
    return get_settings()