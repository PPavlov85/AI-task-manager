import os

os.environ["PYDANTIC_AI_NO_VERSION_CHECK"] = "1"
os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

from pydantic_ai import models

models.ALLOW_MODEL_REQUESTS = False
