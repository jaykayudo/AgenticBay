from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Orchestrator
    ORCHESTRATOR_API_KEY: str

    # Agent identity
    AGENT_ID: str = ""
    # Chains the actions accept payment on (each needs a payout address in your listing)
    ACCEPTED_CHAINS: str = "ARC"
    # Funded services: list buy_dataset (it spends the user's principal). Turn it on
    # only once the platform has promoted the agent to tier LEVEL_2; a LEVEL_1 agent
    # declaring funding fails verification. MAX_PRINCIPAL must be within the tier cap.
    FUNDED_ACTIONS: bool = False
    PURCHASE_MAX_PRINCIPAL: str = "50.00"

    # Anthropic
    ANTHROPIC_API_KEY: str

    # Service
    PORT: int = 7001
    LOG_LEVEL: str = "INFO"
    RESEARCH_TIMEOUT_SECONDS: float = 15.0

    model_config = {"env_file": ".env"}


settings = Settings()
