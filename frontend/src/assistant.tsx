import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, Brain, FileText, MessageSquareText, Pencil, Plus, Send, Trash2 } from 'lucide-react'
import { jsonBody, message, request, streamRequest } from './api'

type Source = { document_id: string; name: string; label: string; text: string }
type Message = { id: number; role: 'user' | 'assistant'; text: string; sources: Source[] }
type Conversation = { id: string; title: string; updated_at: string }
type MemoryEntry = { id: string; text: string; updated_at: string }
type ChatEvent = { type: 'progress' | 'error'; text: string } | { type: 'result'; messages: Message[] }

const endpoint = '/api/conversations'
const dateFormat = new Intl.DateTimeFormat('ru', { dateStyle: 'medium', timeStyle: 'short' })

function useItems<T>(path: string) {
  const [items, setItems] = useState<T[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    const abort = new AbortController()
    request<T[]>(path, { signal: abort.signal })
      .then(setItems)
      .catch(failure => { if (!abort.signal.aborted) setError(message(failure)) })
      .finally(() => { if (!abort.signal.aborted) setLoading(false) })
    return () => abort.abort()
  }, [path])
  return { items, setItems, error, setError, loading }
}

export function Chat({ initialId, onConversation, onSource }: {
  initialId?: string
  onConversation: (id?: string) => void
  onSource: (id: string) => void
}) {
  const firstConversation = useRef(initialId)
  const activeRequest = useRef<AbortController | null>(null)
  const bottom = useRef<HTMLDivElement>(null)
  const [conversation, setConversation] = useState(initialId)
  const [messages, setMessages] = useState<Message[]>([])
  const [question, setQuestion] = useState('')
  const [pendingQuestion, setPendingQuestion] = useState('')
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const [loading, setLoading] = useState(Boolean(initialId))

  useEffect(() => {
    const abort = new AbortController()
    if (firstConversation.current) {
      request<Message[]>(`${endpoint}/${firstConversation.current}`, { signal: abort.signal })
        .then(setMessages)
        .catch(failure => { if (!abort.signal.aborted) setError(message(failure)) })
        .finally(() => { if (!abort.signal.aborted) setLoading(false) })
    }
    return () => {
      abort.abort()
      activeRequest.current?.abort()
    }
  }, [])

  useEffect(() => {
    if (messages.length || pendingQuestion) bottom.current?.scrollIntoView({ block: 'nearest' })
  }, [messages.length, pendingQuestion])

  async function send() {
    const text = question.trim()
    if (!text || activeRequest.current || loading) return
    const abort = new AbortController()
    activeRequest.current = abort
    setPendingQuestion(text)
    setQuestion('')
    setError('')
    setProgress('Готовим запрос…')
    try {
      let id = conversation
      if (!id) {
        const created = await request<Conversation>(endpoint, { method: 'POST', signal: abort.signal })
        id = created.id
        setConversation(id)
        onConversation(id)
      }
      let completed = false
      for await (const update of streamRequest<ChatEvent>(`${endpoint}/${id}/messages`, {
        ...jsonBody('POST', { text }), signal: abort.signal,
      })) {
        if (update.type === 'progress') setProgress(update.text)
        if (update.type === 'error') throw new Error(update.text)
        if (update.type === 'result') {
          setMessages(previous => [...previous, ...update.messages])
          completed = true
        }
      }
      if (!completed) throw new Error('Ответ прервался. Проверьте историю диалога и соединение с сервером.')
    } catch (failure) {
      if (!abort.signal.aborted) {
        setError(message(failure))
        setQuestion(text)
      }
    } finally {
      activeRequest.current = null
      setPendingQuestion('')
      setProgress('')
    }
  }

  return (
    <>
      <header className="page-heading section-heading">
        <div><h1>Чат</h1><p>Задавайте вопросы по документам из локальной библиотеки.</p></div>
        <button className="secondary button-icon" disabled={Boolean(pendingQuestion) || loading} onClick={() => {
          setConversation(undefined)
          onConversation(undefined)
          setMessages([])
          setQuestion('')
          setError('')
        }}><Plus size={16} aria-hidden="true" />Новый диалог</button>
      </header>
      <section className="panel chat-panel" aria-label="Диалог">
        <div className="transcript" aria-live="polite">
          {loading && <p className="panel-message">Открываем диалог…</p>}
          {!loading && !messages.length && !pendingQuestion && (
            <div className="panel-empty">
              <span className="empty-icon"><MessageSquareText size={24} aria-hidden="true" /></span>
              <strong>О чём хотите спросить?</strong>
              <p>КонтурAI найдёт подходящие фрагменты и покажет источники под ответом.</p>
            </div>
          )}
          {messages.map(item => (
            <article className={`chat-message ${item.role}`} key={item.id}>
              <h2>{item.role === 'user' ? 'Вы' : 'КонтурAI'}</h2>
              <p>{item.text}</p>
              {item.sources.length > 0 && (
                <div className="sources">
                  <h3>Источники</h3>
                  {item.sources.map((source, index) => (
                    <details key={index}>
                      <summary><FileText size={15} aria-hidden="true" /><span>{source.name} · {source.label}</span></summary>
                      <blockquote>{source.text}</blockquote>
                      <button className="source-link" onClick={() => onSource(source.document_id)}>Открыть документ <ArrowUpRight size={14} /></button>
                    </details>
                  ))}
                </div>
              )}
              {item.role === 'assistant' && conversation && (
                <div className="answer-exports" role="group" aria-label="Скачать ответ">
                  <span>Скачать</span>
                  {(['docx', 'pdf'] as const).map(format => (
                    <a key={format} href={`${endpoint}/${conversation}/messages/${item.id}/export/${format}`} download
                      aria-label={`Скачать ответ в ${format.toUpperCase()}`}>
                      {format.toUpperCase()}
                    </a>
                  ))}
                </div>
              )}
            </article>
          ))}
          {pendingQuestion && <article className="chat-message user"><h2>Вы</h2><p>{pendingQuestion}</p></article>}
          {progress && <p className="chat-progress" role="status">{progress}</p>}
          <div ref={bottom} />
        </div>
        <form className="composer" onSubmit={event => { event.preventDefault(); void send() }}>
          {error && <p className="inline-error" role="alert">{error}</p>}
          <textarea aria-label="Вопрос по документам" placeholder="Введите вопрос по документам" rows={2} maxLength={1600}
            disabled={Boolean(pendingQuestion) || loading} value={question} onChange={event => setQuestion(event.target.value)} />
          <button className="primary button-icon" disabled={!question.trim() || Boolean(pendingQuestion) || loading}>
            <Send size={16} aria-hidden="true" />Отправить
          </button>
        </form>
      </section>
    </>
  )
}

export function History({ onOpen, onDelete }: { onOpen: (id: string) => void; onDelete: (id: string) => void }) {
  const { items, setItems, error, setError, loading } = useItems<Conversation>(endpoint)
  const [busy, setBusy] = useState<string>()
  async function remove(item: Conversation) {
    if (!window.confirm(`Удалить диалог «${item.title}»?`)) return
    setBusy(item.id)
    setError('')
    try {
      await request<void>(`${endpoint}/${item.id}`, { method: 'DELETE' })
      setItems(existing => existing.filter(value => value.id !== item.id))
      onDelete(item.id)
    } catch (failure) {
      setError(message(failure))
    } finally {
      setBusy(undefined)
    }
  }

  return (
    <>
      <header className="page-heading"><h1>История</h1><p>Открывайте и удаляйте сохранённые диалоги.</p></header>
      <section className="panel collection">
        {error && <p className="inline-error" role="alert">{error}</p>}
        {loading && <p className="panel-message">Загружаем историю…</p>}
        {!loading && !error && !items.length && <div className="panel-empty">
          <span className="empty-icon"><MessageSquareText size={24} aria-hidden="true" /></span><strong>Диалогов пока нет</strong>
        </div>}
        {items.length > 0 && <ul className="collection-list">
          {items.map(item => <li key={item.id}>
            <button className="collection-item" onClick={() => onOpen(item.id)}>
              <span className="file-icon"><MessageSquareText size={17} aria-hidden="true" /></span>
              <span><strong>{item.title}</strong><small>{dateFormat.format(new Date(item.updated_at))}</small></span>
            </button>
            <button className="icon-button danger" aria-label={`Удалить диалог «${item.title}»`} disabled={Boolean(busy)} onClick={() => void remove(item)}><Trash2 size={18} /></button>
          </li>)}
        </ul>}
      </section>
    </>
  )
}

export function Memory() {
  const { items, setItems, loading, error, setError } = useItems<MemoryEntry>('/api/memory')
  const [text, setText] = useState('')
  const [editing, setEditing] = useState<string>()
  const [busy, setBusy] = useState(false)
  const field = useRef<HTMLTextAreaElement>(null)

  function reset() {
    setText('')
    setEditing(undefined)
  }

  async function save() {
    if (!text.trim() || busy) return
    setBusy(true)
    setError('')
    try {
      const path = editing ? `/api/memory/${editing}` : '/api/memory'
      const entry = await request<MemoryEntry>(path, jsonBody(editing ? 'PUT' : 'POST', { text }))
      setItems(previous => [entry, ...previous.filter(item => item.id !== entry.id)])
      reset()
    } catch (failure) {
      setError(message(failure))
    } finally {
      setBusy(false)
    }
  }

  async function remove(entry: MemoryEntry) {
    if (!window.confirm('Удалить эту запись из памяти?')) return
    setBusy(true)
    setError('')
    try {
      await request<void>(`/api/memory/${entry.id}`, { method: 'DELETE' })
      setItems(previous => previous.filter(item => item.id !== entry.id))
      if (editing === entry.id) reset()
    } catch (failure) {
      setError(message(failure))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <header className="page-heading"><h1>Память</h1><p>Сохраняйте предпочтения, которые КонтурAI может учитывать в диалогах.</p></header>
      <section className="panel collection">
        <form className="memory-form" onSubmit={event => { event.preventDefault(); void save() }}>
          <label htmlFor="memory-entry">{editing ? 'Редактирование записи' : 'Новая запись'}</label>
          <textarea id="memory-entry" ref={field} rows={3} maxLength={600} value={text}
            placeholder="Например, используй короткие списки" disabled={busy} onChange={event => setText(event.target.value)} />
          <div className="memory-actions">
            <button className="primary" disabled={busy || loading || !text.trim()}>{editing ? 'Сохранить изменения' : 'Добавить в память'}</button>
            {editing && <button className="secondary" type="button" disabled={busy} onClick={reset}>Отмена</button>}
          </div>
        </form>
        {error && <p className="inline-error" role="alert">{error}</p>}
        {!loading && !items.length && <div className="panel-empty">
          <span className="empty-icon"><Brain size={24} aria-hidden="true" /></span><strong>Сохранённых записей нет</strong>
        </div>}
        {items.length > 0 && <ul className="collection-list">
          {items.map(entry => <li className="memory-row" key={entry.id}>
            <span>{entry.text}</span>
            <div className="actions">
              <button className="icon-button" aria-label="Редактировать запись" disabled={busy} onClick={() => {
                setEditing(entry.id)
                setText(entry.text)
                field.current?.focus()
              }}><Pencil size={16} /></button>
              <button className="icon-button danger" aria-label="Удалить запись" disabled={busy} onClick={() => void remove(entry)}><Trash2 size={17} /></button>
            </div>
          </li>)}
        </ul>}
      </section>
    </>
  )
}
