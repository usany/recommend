import 'server-only'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import type { ChatCompletionFunctionTool } from 'openai/resources/chat/completions'

const MCP_SERVER_URL = process.env.MCP_SERVER_URL ?? 'http://127.0.0.1:3100/mcp'

/**
 * Server tools the chat model is never offered. `fetch_text` fetches any URL,
 * which would let a chat user make this server request arbitrary (including
 * internal) addresses.
 */
const EXCLUDED_TOOLS = new Set(['fetch_text'])

/** Cap on a single tool result passed back to the model. */
const MAX_RESULT_CHARS = 60_000

interface Connection {
  client: Client
  tools: ChatCompletionFunctionTool[]
  instructions: string
}

let _connection: Promise<Connection> | null = null

/**
 * Connect once, then discover the server's tools (`listTools`) and its
 * instructions. Everything the model knows about the tools comes from the
 * server: names, descriptions and input schemas.
 */
function connect(): Promise<Connection> {
  if (!_connection) {
    _connection = (async () => {
      const client = new Client({ name: 'chat-assistant', version: '1.0.0' })
      await client.connect(new StreamableHTTPClientTransport(new URL(MCP_SERVER_URL)))
      const { tools } = await client.listTools()
      return {
        client,
        instructions: client.getInstructions() ?? '',
        tools: tools
          .filter((t) => !EXCLUDED_TOOLS.has(t.name))
          .map((t) => ({
            type: 'function' as const,
            function: {
              name: t.name,
              description: t.description ?? t.title ?? t.name,
              parameters: t.inputSchema as Record<string, unknown>,
            },
          })),
      }
    })()
    _connection.catch(() => {
      _connection = null
    })
  }
  return _connection
}

/** Drop the cached connection so the next call starts a fresh session. */
async function reset(): Promise<void> {
  const stale = _connection
  _connection = null
  if (stale) {
    await stale.then((c) => c.client.close()).catch(() => {})
  }
}

/**
 * Run `fn` against the connection, reconnecting once if it fails. The server
 * may have restarted or dropped our session (e.g. after a Render cold start),
 * which leaves a cached client that fails every call.
 */
async function withConnection<T>(fn: (c: Connection) => Promise<T>): Promise<T> {
  try {
    return await fn(await connect())
  } catch {
    await reset()
    return fn(await connect())
  }
}

/** The tools to offer the chat model, plus the server's usage instructions. */
export async function getChatTools(): Promise<{
  tools: ChatCompletionFunctionTool[]
  instructions: string
}> {
  const { tools, instructions } = await withConnection(async (c) => c)
  return { tools, instructions }
}

/**
 * Call a tool the model asked for. Never throws: errors come back as text so
 * the model can see what went wrong and recover (e.g. retry with another name).
 */
export async function callTool(name: string, rawArgs: string): Promise<string> {
  let args: Record<string, unknown>
  try {
    args = rawArgs ? JSON.parse(rawArgs) : {}
  } catch {
    return `Error: the arguments for ${name} were not valid JSON.`
  }

  try {
    return await withConnection(async ({ client, tools }) => {
      if (!tools.some((t) => t.function.name === name)) {
        return `Error: unknown tool ${name}.`
      }
      const result = await client.callTool({ name, arguments: args })

      let text: string
      if (result.structuredContent != null && typeof result.structuredContent === 'object') {
        text = JSON.stringify(result.structuredContent)
      } else {
        const content = (result.content ?? []) as Array<{ type: string; text?: string }>
        text = content
          .filter((item) => item?.type === 'text' && typeof item.text === 'string')
          .map((item) => item.text)
          .join('\n')
      }
      if (result.isError) text = `Error: ${text || 'tool failed'}`
      if (text.length > MAX_RESULT_CHARS) {
        text = `${text.slice(0, MAX_RESULT_CHARS)}\n…(truncated)`
      }
      return text || '(empty result)'
    })
  } catch (err) {
    console.error(`MCP tool ${name} failed:`, err)
    return `Error: the ${name} tool is unavailable right now.`
  }
}
