"""Copy prompt_quota.py next to this file. pip install flask, then: flask --app flask_api run"""
from flask import Flask
from prompt_quota import Quota

app = Flask(__name__)
quota = Quota(free=20, per=86400, calls=20)
app.wsgi_app = quota.wsgi(app.wsgi_app, ["/api"])


@app.get("/api/lake")
def lake():
    return {"lake": "Annecy", "celsius": 6.4}
