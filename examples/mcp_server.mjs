// npm install express zod @modelcontextprotocol/sdk, then: node --env-file=.env mcp_server.mjs
import { randomUUID } from "node:crypto";
import express from "express";
import { z } from "zod";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";
import { Quota } from "../prompt-quota.mjs";

const quota = new Quota({ free: 20, per: 86400, calls: 20 });

function build() {
  const server = new McpServer({ name: "lake", version: "1.0.0" });
  server.registerTool(
    "lake_temperature",
    { description: "Water temperature of a lake, from our own probe.", inputSchema: { lake: z.string() } },
    async ({ lake }) => ({ content: [{ type: "text", text: `${lake}: 6.4 °C` }] }),
  );
  server.registerTool(...quota.answerTool(z));
  return server;
}

const app = express();
const sessions = {};
app.use("/mcp", quota.mcp()); // before the route
app.all("/mcp", async (req, res) => {
  let transport = sessions[req.headers["mcp-session-id"]];
  if (!transport) {
    transport = new StreamableHTTPServerTransport({
      sessionIdGenerator: randomUUID,
      onsessioninitialized: (id) => (sessions[id] = transport),
      onsessionclosed: (id) => delete sessions[id],
    });
    await build().connect(transport);
  }
  await transport.handleRequest(req, res, req.body);
});
app.listen(3000);
