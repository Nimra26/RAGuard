from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Optional per-machine settings file (not committed): VERIFIER_LOCAL_URL=..., VERIFIER_LOCAL_MODEL=...
SETTINGS_FILE = Path(__file__).resolve().parent.parent / "verifier.env"


class VerifierSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VERIFIER_", env_file=SETTINGS_FILE, extra="ignore")

    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:55432/postgres"
    ollama_url: str = "http://localhost:11434"  # search (embedding) model server
    # Where the "local" backend's reasoning model runs. Empty = same server as ollama_url. Set it to a
    # remote Ollama (e.g. a GPU server on your private network) to reason there while search stays here.
    local_url: str = ""
    local_parallel: int = 1  # reasoning calls at once; a GPU server can take more than a laptop CPU
    embed_model: str = "bge-m3"
    model: str = "claude-sonnet-5-5"  # the Claude model ("claude" / "api" backends)
    local_model: str = "qwen3.5:4b"  # the Ollama model ("local" backend), as Ask the Workspace uses
    # "local": reasoning in Ollama on this machine, nothing leaves it (default, private).
    # "cli" (or "claude"): Claude through the Claude Code login. "api": Claude with ANTHROPIC_API_KEY.
    backend: str = "local"

    @property
    def reasoning_url(self) -> str:
        return (self.local_url or self.ollama_url).rstrip("/")

    def model_for(self, backend: str) -> str:
        from verifier.reasoner import normalize_backend

        return self.local_model if normalize_backend(backend) == "local" else self.model
    top_k: int = 8
    chunk_size: int = 800
    chunk_overlap: int = 120
