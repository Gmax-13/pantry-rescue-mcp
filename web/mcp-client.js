// Minimal MCP client for the browser (Streamable HTTP transport).
//
// It speaks JSON-RPC 2.0 to the MCP endpoint exactly like VS Code or the
// Python SDK do: initialize -> notifications/initialized -> tools/list,
// tools/call, resources/list ... Every request carries the API key.

const CLIENT_INFO = { name: "pantry-rescue-website", version: "1.0.0" };
const REQUESTED_PROTOCOL = "2025-06-18";

export class McpError extends Error {
  constructor(message, { status, sessionExpired } = {}) {
    super(message);
    this.status = status; // HTTP status, e.g. 401 when the key is wrong
    this.sessionExpired = Boolean(sessionExpired);
  }
}

export class McpClient {
  constructor(url, { apiKey, onTraffic } = {}) {
    this.url = url;
    this.apiKey = apiKey;
    this.sessionId = null;
    this.protocolVersion = null;
    this.serverInfo = null;
    this.nextId = 1;
    this.onTraffic = onTraffic || (() => {});
    this._connecting = null;
  }

  get connected() {
    return this.sessionId !== null;
  }

  async connect() {
    if (!this._connecting) {
      this._connecting = this._handshake().finally(() => (this._connecting = null));
    }
    return this._connecting;
  }

  async _handshake() {
    this.sessionId = null;
    const result = await this._request("initialize", {
      protocolVersion: REQUESTED_PROTOCOL,
      capabilities: {},
      clientInfo: CLIENT_INFO,
    });
    this.protocolVersion = result.protocolVersion;
    this.serverInfo = result.serverInfo;
    await this._post({ jsonrpc: "2.0", method: "notifications/initialized" });
    return result;
  }

  async listTools() {
    return (await this._withSession(() => this._request("tools/list", {}))).tools;
  }

  async listResources() {
    return (await this._withSession(() => this._request("resources/list", {}))).resources;
  }

  // Calls a tool and returns its structured result. Tool errors are thrown.
  async callTool(name, args = {}, { silent = false } = {}) {
    const result = await this._withSession(() =>
      this._request("tools/call", { name, arguments: args }, silent)
    );
    const text = (result.content || [])
      .filter((part) => part.type === "text")
      .map((part) => part.text)
      .join("\n");
    if (result.isError) {
      throw new McpError(text.replace(/^Error executing tool \w+: /, "") || "Tool failed.");
    }
    return result.structuredContent ?? JSON.parse(text);
  }

  // Ends the MCP session on the server (when the page closes or on sign out).
  close() {
    if (!this.sessionId) return;
    fetch(this.url, { method: "DELETE", headers: this._headers(), keepalive: true }).catch(() => {});
    this.sessionId = null;
  }

  async _withSession(operation) {
    if (!this.connected) await this.connect();
    try {
      return await operation();
    } catch (error) {
      if (error.sessionExpired) {
        // The server restarted and forgot our session: reconnect once.
        await this.connect();
        return operation();
      }
      throw error;
    }
  }

  _headers() {
    const headers = {
      "Content-Type": "application/json",
      Accept: "application/json, text/event-stream",
      Authorization: `Bearer ${this.apiKey}`,
    };
    if (this.sessionId) headers["Mcp-Session-Id"] = this.sessionId;
    if (this.protocolVersion) headers["Mcp-Protocol-Version"] = this.protocolVersion;
    return headers;
  }

  async _request(method, params, silent = false) {
    const id = this.nextId++;
    const started = performance.now();
    const label = method === "tools/call" ? `tools/call → ${params.name}` : method;
    try {
      const reply = await this._post({ jsonrpc: "2.0", id, method, params }, id);
      if (reply.error) throw new McpError(reply.error.message || "MCP request failed.");
      const failed = Boolean(reply.result && reply.result.isError);
      if (failed || !silent) this.onTraffic({ label, ok: !failed, ms: performance.now() - started });
      return reply.result;
    } catch (error) {
      this.onTraffic({ label, ok: false, ms: performance.now() - started });
      throw error;
    }
  }

  async _post(message, expectId) {
    const response = await fetch(this.url, {
      method: "POST",
      headers: this._headers(),
      body: JSON.stringify(message),
    });

    const session = response.headers.get("Mcp-Session-Id");
    if (session) this.sessionId = session;

    if (response.status === 401) {
      const body = await response.json().catch(() => ({}));
      throw new McpError(body.message || "Invalid API key.", { status: 401 });
    }
    if (response.status === 404 && this.sessionId && message.method !== "initialize") {
      this.sessionId = null;
      throw new McpError("MCP session expired.", { status: 404, sessionExpired: true });
    }
    if (!response.ok) {
      const body = await response.text();
      throw new McpError(`MCP server returned HTTP ${response.status}. ${body}`.trim(), {
        status: response.status,
      });
    }
    if (expectId === undefined) return null; // notification: 202 Accepted

    const type = response.headers.get("Content-Type") || "";
    const body = await response.text();
    const messages = type.includes("text/event-stream") ? parseEventStream(body) : [JSON.parse(body)];
    const reply = messages.find((m) => m && m.id === expectId);
    if (!reply) throw new McpError("No reply from the MCP server.");
    return reply;
  }
}

function parseEventStream(text) {
  const messages = [];
  for (const event of text.split(/\r?\n\r?\n/)) {
    const data = event
      .split(/\r?\n/)
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trimStart())
      .join("\n");
    if (!data) continue;
    try {
      messages.push(JSON.parse(data));
    } catch {
      /* ignore non-JSON events */
    }
  }
  return messages;
}
