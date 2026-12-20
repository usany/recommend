'use client'

import { useState, useRef, useEffect } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import './chat.css'

interface Message {
  id: string
  text: string
  sender: 'user' | 'bot'
  timestamp: Date
}

interface Chat {
  id: string
  title: string
  messages: Message[]
  history: { role: 'user' | 'assistant'; content: string }[]
  updatedAt: number
}

const STORAGE_KEY = 'chat-assistant:chats'
const DEFAULT_TITLE = 'New chat'
const GREETING = 'How can I help you today?'

const createChat = (): Chat => ({
  id: Date.now().toString(),
  title: DEFAULT_TITLE,
  messages: [{ id: '1', text: GREETING, sender: 'bot', timestamp: new Date() }],
  history: [],
  updatedAt: Date.now(),
})

// Stored chats are JSON, so timestamps come back as strings and need reviving.
const loadChats = (): Chat[] => {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw) as Chat[]
    return parsed.map((chat) => ({
      ...chat,
      messages: chat.messages.map((m) => ({ ...m, timestamp: new Date(m.timestamp) })),
    }))
  } catch {
    return []
  }
}

const saveChats = (chats: Chat[]) => {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(chats))
  } catch {
    // Storage can be unavailable (private mode, blocked site data); chats still work in memory.
  }
}

const formatUpdated = (timestamp: number) => {
  const date = new Date(timestamp)
  const isToday = date.toDateString() === new Date().toDateString()
  return isToday
    ? date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    : date.toLocaleDateString([], { month: 'short', day: 'numeric' })
}

export default function Page() {
  const [chats, setChats] = useState<Chat[]>([])
  const [activeChatId, setActiveChatId] = useState<string>('')
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [menuChatId, setMenuChatId] = useState<string | null>(null)
  const [input, setInput] = useState('')
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [isConnected, setIsConnected] = useState(true)
  const messagesEndRef = useRef<HTMLDivElement>(null)

  const activeChat = chats.find((chat) => chat.id === activeChatId)
  const messages = activeChat?.messages ?? []
  // A chat with no user message yet is a new chat: the greeting and input sit in the middle of the screen.
  const isNewChat = !messages.some((m) => m.sender === 'user')
  const recentChats = [...chats].sort((a, b) => b.updatedAt - a.updatedAt)

  // Load saved chats after mount so server and client markup match.
  useEffect(() => {
    // Desktop keeps the sidebar visible by default; mobile starts with it hidden.
    setSidebarOpen(window.matchMedia('(min-width: 641px)').matches)

    const saved = loadChats()
    const initial = saved.length > 0 ? saved : [createChat()]
    setChats(initial)
    setActiveChatId([...initial].sort((a, b) => b.updatedAt - a.updatedAt)[0].id)
  }, [])

  useEffect(() => {
    if (chats.length > 0) saveChats(chats)
  }, [chats])

  // Close the delete popover on an outside click or Escape.
  useEffect(() => {
    if (!menuChatId) return

    const handlePointerDown = (e: MouseEvent) => {
      if (e.target instanceof Element && e.target.closest('.chat-item-actions')) return
      setMenuChatId(null)
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenuChatId(null)
    }

    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [menuChatId])

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }

  useEffect(() => {
    scrollToBottom()
  }, [messages])

  // OpenCode can take a few seconds to start (or restart), so keep polling until it answers.
  useEffect(() => {
    if (isConnected) return

    let cancelled = false
    let timer: ReturnType<typeof setTimeout>

    const checkConnection = async () => {
      try {
        const response = await fetch('/api/health')
        if (!response.ok) throw new Error(`Health check failed: ${response.status}`)
        if (cancelled) return
        setIsConnected(true)
        setError(null)
      } catch {
        if (cancelled) return
        setError('Waiting for the server… Please try again.')
        timer = setTimeout(checkConnection, 2000)
      }
    }

    checkConnection()
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [isConnected])

  const updateChat = (chatId: string, update: (chat: Chat) => Chat) => {
    setChats((prev) => prev.map((chat) => (chat.id === chatId ? update(chat) : chat)))
  }

  // On mobile the sidebar is an overlay, so close it after picking a chat.
  const closeSidebarOnMobile = () => {
    if (window.matchMedia('(max-width: 640px)').matches) setSidebarOpen(false)
  }

  const handleNewChat = () => {
    // Reuse the current chat if nothing has been said in it yet.
    if (activeChat && !activeChat.messages.some((m) => m.sender === 'user')) {
      closeSidebarOnMobile()
      return
    }
    const chat = createChat()
    setChats((prev) => [...prev, chat])
    setActiveChatId(chat.id)
    setError(null)
    closeSidebarOnMobile()
  }

  const handleSelectChat = (chatId: string) => {
    setActiveChatId(chatId)
    setError(null)
    closeSidebarOnMobile()
  }

  const handleDeleteChat = (chatId: string) => {
    setMenuChatId(null)
    const remaining = chats.filter((chat) => chat.id !== chatId)
    // Always keep one chat so the saved list is never emptied, which would bring deleted chats back on reload.
    const next = remaining.length > 0 ? remaining : [createChat()]
    setChats(next)

    if (chatId === activeChatId) {
      setActiveChatId([...next].sort((a, b) => b.updatedAt - a.updatedAt)[0].id)
      setError(null)
    }
  }

  const handleSend = async () => {
    if (!input.trim() || !isConnected || !activeChat) return

    const chatId = activeChat.id
    const userInput = input
    const history = activeChat.history

    const userMessage: Message = {
      id: Date.now().toString(),
      text: userInput,
      sender: 'user',
      timestamp: new Date(),
    }

    updateChat(chatId, (chat) => ({
      ...chat,
      title: chat.title === DEFAULT_TITLE ? userInput.trim().slice(0, 40) : chat.title,
      messages: [...chat.messages, userMessage],
      updatedAt: Date.now(),
    }))
    setInput('')
    setIsLoading(true)
    setError(null)

    try {
      const response = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: userInput, history }),
      })
      // An empty or non-JSON body (timeout, proxy error page) must not surface as a JSON parse error.
      const raw = await response.text()
      let data: { message?: string; error?: string } = {}
      try {
        data = raw ? (JSON.parse(raw) as typeof data) : {}
      } catch {
        data = {}
      }
      if (!response.ok) {
        throw new Error(data.error ?? `Server error: ${response.status}`)
      }
      if (typeof data.message !== 'string') {
        throw new Error('The server returned an unexpected response.')
      }
      // Capture the narrowed value: narrowing of data.message doesn't carry into the updater closure.
      const reply: string = data.message

      const botMessage: Message = {
        id: (Date.now() + 1).toString(),
        text: reply,
        sender: 'bot',
        timestamp: new Date(),
      }

      // Append this turn to the chat's history so the model can recall prior messages.
      updateChat(chatId, (chat) => ({
        ...chat,
        history: [
          ...chat.history,
          { role: 'user', content: userInput },
          { role: 'assistant', content: reply },
        ],
        messages: [...chat.messages, botMessage],
        updatedAt: Date.now(),
      }))
    } catch (err) {
      const message =
        err instanceof Error && err.message !== 'Failed to process message'
          ? err.message
          : 'Something went wrong while processing your message. Please try again.'
      setError(message)
      console.error('Send error:', err)
    } finally {
      setIsLoading(false)
    }
  }

  const handleKeyPress = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }

  return (
    <div className="app-shell">
      <button
        type="button"
        className="sidebar-toggle"
        onClick={() => setSidebarOpen((open) => !open)}
        aria-label="Toggle recent chats"
      >
        ☰
      </button>

      <aside className={`sidebar ${sidebarOpen ? 'open' : ''}`}>
        <div className="sidebar-header">
          <button type="button" onClick={handleNewChat} className="new-chat-button">
            + New chat
          </button>
        </div>
        <p className="sidebar-label">Recent chats</p>
        <ul className="chat-list">
          {recentChats.map((chat) => (
            <li key={chat.id}>
              <button
                type="button"
                onClick={() => handleSelectChat(chat.id)}
                className={`chat-item ${chat.id === activeChatId ? 'active' : ''}`}
              >
                <span className="chat-item-title">{chat.title}</span>
                <span className="chat-item-date">{formatUpdated(chat.updatedAt)}</span>
              </button>
              <div className="chat-item-actions">
                <button
                  type="button"
                  className="chat-item-menu-button"
                  onClick={() => setMenuChatId((open) => (open === chat.id ? null : chat.id))}
                  aria-label={`Options for ${chat.title}`}
                  aria-haspopup="dialog"
                  aria-expanded={menuChatId === chat.id}
                >
                  ⋯
                </button>
                {menuChatId === chat.id && (
                  <div role="dialog" aria-label="Delete chat" className="chat-delete-popover">
                    <p>Delete this chat?</p>
                    <div className="chat-delete-popover-actions">
                      <button
                        type="button"
                        className="chat-delete-cancel"
                        onClick={() => setMenuChatId(null)}
                      >
                        Cancel
                      </button>
                      <button
                        type="button"
                        className="chat-delete-confirm"
                        onClick={() => handleDeleteChat(chat.id)}
                      >
                        Delete
                      </button>
                    </div>
                  </div>
                )}
              </div>
            </li>
          ))}
        </ul>
      </aside>

      {sidebarOpen && (
        <button
          type="button"
          className="sidebar-backdrop"
          onClick={() => setSidebarOpen(false)}
          aria-label="Close recent chats"
        />
      )}

      <div className={`chatbot-container${isNewChat ? ' is-new-chat' : ''}`}>
        {error && (
          <div className="error-banner">
            <p>⚠️ {error}</p>
          </div>
        )}

        <div className="messages-container">
          {messages.map((message) => (
            <div
              key={message.id}
              className={`message ${message.sender === 'user' ? 'user-message' : 'bot-message'}`}
            >
              <div className="message-bubble">
                {message.sender === 'bot' ? (
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{message.text}</ReactMarkdown>
                ) : (
                  <p>{message.text}</p>
                )}
                <span className="timestamp" suppressHydrationWarning>
                  {message.timestamp.toLocaleTimeString([], {
                    hour: '2-digit',
                    minute: '2-digit',
                  })}
                </span>
              </div>
            </div>
          ))}
          {isLoading && (
            <div className="message bot-message">
              <div className="message-bubble">
                <div className="typing-indicator">
                  <span></span>
                  <span></span>
                  <span></span>
                </div>
              </div>
            </div>
          )}
          <div ref={messagesEndRef} />
        </div>

        <div className="input-container">
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyPress={handleKeyPress}
            placeholder="Type your message..."
            disabled={isLoading || !isConnected || !activeChat}
            className="message-input"
          />
          <button
            type="button"
            onClick={handleSend}
            disabled={isLoading || !input.trim() || !isConnected || !activeChat}
            className="send-button"
          >
            Send
          </button>
        </div>
      </div>
    </div>
  )
}
