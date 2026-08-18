import time
from hashlib import sha256

from fastapi import FastAPI, Header
from pydantic import BaseModel

app = FastAPI(title="TestOps Fixture API", version="1.0.0")


class EchoBody(BaseModel):
    value: str


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/delay/{seconds}")
def delay(seconds: int) -> dict[str, int]:
    time.sleep(min(max(seconds, 0), 10))
    return {"delay_seconds": seconds}


@app.get("/status/{status_code}")
def status(status_code: int) -> dict[str, int]:
    return {"status_code": status_code}


@app.post("/echo")
def echo(body: EchoBody, x_fixture_token: str | None = Header(default=None)) -> dict[str, str | None]:
    return {
        "value": body.value,
        "fixture_value_sha256": sha256(x_fixture_token.encode()).hexdigest() if x_fixture_token else None,
    }
