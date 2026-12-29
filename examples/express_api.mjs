// npm install express, then: node --env-file=.env express_api.mjs
import express from "express";
import { Quota } from "../prompt-quota.mjs";

const app = express();
const quota = new Quota({ free: 20, per: 86400, calls: 20 });
app.use("/api", quota.express());
app.get("/api/lake", (req, res) => res.json({ lake: "Annecy", celsius: 6.4 }));
app.listen(3000);
