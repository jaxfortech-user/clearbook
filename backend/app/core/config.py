from pydantic_settings import BaseSettings
from typing import List
from pydantic import Field


class Settings(BaseSettings):
    APP_NAME: str = "Clearbook"
    APP_VERSION: str = "0.1.0"
    RELEASE_SHA: str = "local"
    DEBUG: bool = False
    ACCOUNTING_WORKERS: int = Field(default=2,ge=1,le=4)
    SECRET_KEY: str

    DATABASE_URL: str
    REDIS_URL: str = "redis://localhost:6379/0"

    # Leave unset in production when using an EC2/ECS IAM role.
    AWS_ACCESS_KEY_ID: str | None = None
    AWS_SECRET_ACCESS_KEY: str | None = None
    AWS_REGION: str = "ap-south-1"
    S3_BUCKET_NAME: str
    S3_SERVER_SIDE_ENCRYPTION: str = "AES256"
    S3_KMS_KEY_ID: str | None = None
    SQS_QUEUE_URL: str

    OPENAI_API_KEY: str = ""
    SIGNUP_TURNSTILE_SECRET: str = ""
    SIGNUP_HOSTNAME: str = ""
    # Verified SES sender for alerts (e.g. "alerts@clearbook.example"). Empty = no email, in-app banner only.
    ALERT_EMAIL_FROM: str = ""
    ALLOWED_ORIGINS: List[str] = [
        "http://localhost:3000",
        "https://clearbook-inky.vercel.app",
    ]

    class Config:
        env_file = ".env"


settings = Settings()
