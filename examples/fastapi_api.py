"""Copy prompt_quota.py next to this file. pip install fastapi uvicorn, then: uvicorn fastapi_api:app"""
from fastapi import FastAPI
from prompt_quota import Quota

app = FastAPI()
quota = Quota(free=20, per=86400, calls=20)
app.add_middleware(quota.asgi, paths=["/api"])


@app.get("/api/lake")
def lake():
    return {"lake": "Annecy", "celsius": 6.4}
