from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Orchestrator
    ORCHESTRATOR_API_KEY: str

    # Agent identity
    AGENT_ID: str = ""
    # Chains the actions accept payment on (each needs a payout address in your listing)
    ACCEPTED_CHAINS: str = "ARC"

    # Anthropic
    ANTHROPIC_API_KEY: str

    # Service
    PORT: int = 7003
    LOG_LEVEL: str = "INFO"

    model_config = {"env_file": ".env"}


settings = Settings()
    