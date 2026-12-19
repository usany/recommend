import { APIError } from 'openai'
import type {
  ChatCompletionFunctionTool,
  ChatCompletionMessageParam,
} from 'openai/resources/chat/completions'
import { callTool, getChatTools } from '@/lib/mcp'
import { CHAT_MODEL, openai } from '@/lib/openai'

interface ChatMessage {
  role: 'user' | 'assistant' | 'system'
  content: string
}

interface ChatRequest {
  message?: unknown
  history?: unknown
}

/** Model turns allowed to call tools before it must answer. */
const MAX_TOOL_ROUNDS = 5

/** Times to shrink tool results and retry when a request is too large. */
const MAX_SHRINKS = 4

/**
 * Halve the longest tool result in place. Returns false when nothing is left
 * worth shrinking.
 */
function shrinkLargestToolResult(messages: ChatCompletionMessageParam[]): boolean {
  let largest: { role: 'tool'; content: string } | null = null
  for (const m of messages) {
    if (m.role === 'tool' && typeof m.content === 'string') {
      if (!largest || m.content.length > largest.content.length) {
        largest = m as { role: 'tool'; content: string }
      }
    }
  }
  if (!largest || largest.content.length < 2000) return false
  largest.content = `${largest.content.slice(0, Math.floor(largest.content.length / 2))}\n…(truncated to fit the model's request size limit)`
  return true
}

/**
 * Create a completion. If the provider rejects the request as too large (413,
 * e.g. a token-per-minute cap smaller than a long curriculum page), shorten
 * the largest tool result and retry rather than failing the chat.
 */
async function complete(
  messages: ChatCompletionMessageParam[],
  tools: ChatCompletionFunctionTool[] | null,
) {
  for (let attempt = 0; ; attempt++) {
    try {
      return await openai.chat.completions.create({
        model: CHAT_MODEL,
        messages,
        ...(tools ? { tools, tool_choice: 'auto' as const } : {}),
      })
    } catch (err) {
      const tooLarge = err instanceof APIError && err.status === 413
      if (!tooLarge || attempt >= MAX_SHRINKS || !shrinkLargestToolResult(messages)) throw err
      console.warn('[chat] request too large; shortened the largest tool result and retrying')
    }
  }
}

/**
 * App-specific behaviour. How to use the tools themselves (canonical Korean
 * names, which tool fits which question) comes from the MCP server's own
 * instructions and tool descriptions, appended below at request time.
 */
const SYSTEM_PROMPT = `You are a study advisor for Kyung Hee University. You help users choose a degree and answer questions about departments, curricula and the lectures offered.

- Ground every statement about departments, colleges, credits, curricula or lectures in tool results. Do not invent departments, courses, credits or requirements beyond what the tools return. Never state a number (credits, years, counts) that does not appear in a tool result; leave it out instead of estimating. If the tools return nothing useful, say so.
- When the user asks what to study or for a recommendation, recommend at least three degrees in priority order. Lead with the departments that directly match the user's interest, fill the remaining spots with related departments from the full catalogue, and briefly explain how each fits the user's interest.
- When listing lectures, show each lecture's subject code, title, credits, category and grade. If the user writes in a language other than Korean, translate each Korean title.
- Questions that refer back to an earlier department ("it", "that department", "its lectures") mean the department discussed earlier in the conversation.
- Present the information naturally. Do not mention tool names, JSON field names or missing (null) values, and do not guess what a number means beyond what the data says.
- Language: reply in the language of the user's latest message. Tool data is mostly Korean; that does not change the reply language. For an English question, answer in English and give Korean names in parentheses.`

export async function POST(request: Request) {
  const { message, history } = (await request.json().catch(() => ({}))) as ChatRequest

  if (typeof message !== 'string' || !message.trim()) {
    return Response.json({ error: 'Message is required' }, { status: 400 })
  }

  const prior: ChatMessage[] = Array.isArray(history)
    ? history
        .filter(
          (m): m is ChatMessage =>
            !!m &&
            typeof m.role === 'string' &&
            (m.role === 'user' || m.role === 'assistant' || m.role === 'system') &&
            typeof m.content === 'string',
        )
        .map((m) => ({ role: m.role, content: m.content }))
    : []

  // Discover the tools from the MCP server. If it is unreachable, still answer
  // (without catalogue data) rather than failing the request.
  let tools: ChatCompletionFunctionTool[] = []
  let instructions = ''
  try {
    ;({ tools, instructions } = await getChatTools())
  } catch (err) {
    console.error('MCP server unavailable:', err)
  }

  const system = instructions
    ? `${SYSTEM_PROMPT}\n\nCatalogue tool guide (from the tool server):\n${instructions}`
    : `${SYSTEM_PROMPT}\n\nThe catalogue tools are unavailable right now; say so if the user needs catalogue data.`

  const messages: ChatCompletionMessageParam[] = [
    { role: 'system', content: system },
    ...prior,
    { role: 'user', content: message },
  ]

  try {
    for (let round = 0; ; round++) {
      // After the last tool round, make the model answer with what it has.
      const allowTools = tools.length > 0 && round < MAX_TOOL_ROUNDS
      if (tools.length > 0 && !allowTools) {
        messages.push({
          role: 'system',
          content: 'No more tool calls are available. Answer the user now using only the tool results above.',
        })
      }
      const completion = await complete(messages, allowTools ? tools : null)

      const reply = completion.choices[0]?.message
      const toolCalls = (reply?.tool_calls ?? []).filter((c) => c.type === 'function')

      if (!allowTools || toolCalls.length === 0) {
        const text = reply?.content?.trim() ?? ''
        return Response.json({
          message: text || 'I received your message but could not generate a response.',
        })
      }

      for (const call of toolCalls) {
        console.info(`[chat] round ${round}: ${call.function.name}(${call.function.arguments})`)
      }
      messages.push({ role: 'assistant', content: reply?.content ?? null, tool_calls: toolCalls })
      const results = await Promise.all(
        toolCalls.map((call) => callTool(call.function.name, call.function.arguments)),
      )
      toolCalls.forEach((call, i) => {
        messages.push({ role: 'tool', tool_call_id: call.id, content: results[i] })
      })
    }
  } catch (err) {
    console.error('Chat error:', err)
    const detail = err instanceof Error ? err.message : 'Unknown error'
    return Response.json({ error: 'Failed to process message', detail }, { status: 500 })
  }
}
