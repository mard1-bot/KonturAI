import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowUpRight, Brain, FileText, MessageSquareText, PanelRight, Pencil, Plus, Search, Send, Trash2, X } from 'lucide-react'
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
  const [revision, setRevision] = useState(0)
  const reload = useCallback(() => setRevision(current => current + 1), [])
  useEffect(() => {
    const abort = new AbortController()
    request<T[]>(path, { signal: abort.signal })
      .then(next => {
        setItems(next)
        setError('')
      })
      .catch(failure => { if (!abort.signal.aborted) setError(message(failure)) })
      .finally(() => { if (!abort.signal.aborted) setLoading(false) })
    return () => abort.abort()
  }, [path, revision])
  return { items, setItems, error, setError, loading, reload }
}

export function useConversations() {
  return useItems<Conversation>(endpoint)
}

type Conversations = ReturnType<typeof useConversations>

export function RecentConversations({ history, selected, onOpen, onNew }: {
  history: Conversations
  selected?: string
  onOpen: (id: string) => void
  onNew: () => void
}) {
  const [filter, setFilter] = useState('')
  const query = filter.trim().toLocaleLowerCase('ru')
  const visible = history.items.filter(item => item.title.toLocaleLowerCase('ru').includes(query))
  return (
    <section className="recent" aria-labelledby="recent-title">
      <div className="recent-heading">
        <h2 id="recent-title">Диалоги</h2>
        <button className="icon-button" type="button" onClick={onNew} aria-label="Новый диалог" title="Новый диалог">
          <Plus size={18} aria-hidden="true" />
        </button>
      </div>
      <label className="recent-search">
        <Search size={15} aria-hidden="true" />
        <input type="search" placeholder="Поиск по диалогам" aria-label="Поиск по диалогам" value={filter}
          onChange={event => setFilter(event.target.value)} />
      </label>
      {history.error && <p className="recent-status" role="alert">{history.error}</p>}
      {history.loading && <p className="recent-status" role="status">Загружаем диалоги…</p>}
      {!history.loading && !history.error && !visible.length && <p className="recent-status">
        {query ? 'Диалоги не найдены' : 'Сохранённых диалогов пока нет'}
      </p>}
      {visible.length > 0 && (
        <ul className="recent-list">
          {visible.map(item => (
            <li key={item.id}>
              <button type="button" aria-current={item.id === selected ? 'true' : undefined}
                aria-label={`Открыть диалог «${item.title}»`} onClick={() => onOpen(item.id)}>
                <MessageSquareText size={16} aria-hidden="true" />
                <span>{item.title}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

export function Chat({ initialId, onConversation, onHistoryChange, onNew, onSource }: {
  initialId?: string
  onConversation: (id?: string) => void
  onHistoryChange: () => void
  onNew: () => void
  onSource: (id: string) => void
}) {
  const firstConversation = useRef(initialId)
  const activeRequest = useRef<AbortController | null>(null)
  const transcript = useRef<HTMLDivElement>(null)
  const sourcesHeading = useRef<HTMLHeadingElement>(null)
  const sourcesToggle = useRef<HTMLButtonElement>(null)
  const [conversation, setConversation] = useState(initialId)
  const [messages, setMessages] = useState<Message[]>([])
  const [question, setQuestion] = useState('')
  const [pendingQuestion, setPendingQuestion] = useState('')
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const [loading, setLoading] = useState(Boolean(initialId))
  const [sourcesOpen, setSourcesOpen] = useState(() => window.matchMedia('(min-width: 1120px)').matches)
  const [selectedReply, setSelectedReply] = useState<number>()
  const latestReply = messages.filter(item => item.role === 'assistant').at(-1)
  const activeReply = messages.find(item => item.id === selectedReply) ?? latestReply
  const sources = activeReply?.sources ?? []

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
    if (transcript.current && (messages.length || pendingQuestion)) {
      transcript.current.scrollTop = transcript.current.scrollHeight
    }
  }, [messages.length, pendingQuestion])

  async function send() {
    const text = question.trim()
    if (!text || activeRequest.current || loading) return
    const abort = new AbortController()
    activeRequest.current = abort
    setPendingQuestion(text)
    setQuestion('')
    setError('')
    setSelectedReply(undefined)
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
      onHistoryChange()
    }
  }

  function showSources(reply?: Message) {
    if (reply) setSelectedReply(reply.id)
    setSourcesOpen(true)
    requestAnimationFrame(() => sourcesHeading.current?.focus())
  }

  function closeSources() {
    setSourcesOpen(false)
    sourcesToggle.current?.focus()
  }

  return (
    <div className={`chat-layout${sourcesOpen ? ' with-sources' : ''}`}>
      <div className="chat-canvas">
        <header className="chat-heading">
          <div><h1>Чат</h1><p>Вопросы по документам из библиотеки</p></div>
          <div className="chat-heading-actions">
            <button className="secondary button-icon compact-new-chat" type="button" aria-label="Новый диалог"
              disabled={Boolean(pendingQuestion) || loading} onClick={onNew}><Plus size={17} aria-hidden="true" /></button>
            <button className="secondary button-icon sources-toggle" type="button" ref={sourcesToggle}
              aria-expanded={sourcesOpen} aria-controls={sourcesOpen ? 'chat-sources' : undefined}
              onClick={() => sourcesOpen ? closeSources() : showSources()}>
              <PanelRight size={16} aria-hidden="true" />Источники
            </button>
          </div>
        </header>
        <section className="chat-panel" aria-label="Диалог">
          <div className="transcript" ref={transcript} aria-live="polite">
            {loading && <p className="panel-message">Открываем диалог…</p>}
            {!loading && !messages.length && !pendingQuestion && (
              <div className="chat-welcome">
                <span className="empty-icon"><MessageSquareText size={25} aria-hidden="true" /></span>
                <h2>О чём хотите спросить?</h2>
                <p>Задайте вопрос по документам из библиотеки. КонтурAI покажет фрагменты, на которых основан ответ.</p>
              </div>
            )}
            {messages.map(item => (
              <article className={`chat-message ${item.role}`} key={item.id}>
                <h2>{item.role === 'user' ? 'Вы' : 'КонтурAI'}</h2>
                <p>{item.text}</p>
                {item.role === 'assistant' && conversation && (
                  <div className="answer-exports" role="group" aria-label="Действия с ответом">
                    {item.sources.length > 0 && (
                      <button type="button" className="answer-sources" aria-label="Источники ответа"
                        aria-pressed={sourcesOpen && activeReply?.id === item.id} onClick={() => showSources(item)}>
                        <FileText size={14} aria-hidden="true" />Источники · {item.sources.length}
                      </button>
                    )}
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
      </div>
      {sourcesOpen && (
        <aside className="source-panel" id="chat-sources" aria-labelledby="sources-heading">
          <div className="source-panel-heading">
            <h2 id="sources-heading" ref={sourcesHeading} tabIndex={-1}>Источники ответа</h2>
            <button className="icon-button" type="button" aria-label="Закрыть панель источников" onClick={closeSources}>
              <X size={17} aria-hidden="true" />
            </button>
          </div>
          {sources.length > 0 ? (
            <div className="source-stack" key={activeReply?.id}>
              {sources.map((source, index) => (
                <details className="source-entry" key={index} open={index === 0}>
                  <summary>
                    <FileText size={16} aria-hidden="true" />
                    <span><strong>{source.name}</strong><small>{source.label}</small></span>
                  </summary>
                  <blockquote>{source.text}</blockquote>
                  <button className="source-link" onClick={() => onSource(source.document_id)}>
                    Открыть документ <ArrowUpRight size={14} aria-hidden="true" />
                  </button>
                </details>
              ))}
            </div>
          ) : (
            <div className="source-empty">
              <span className="empty-icon"><FileText size={21} aria-hidden="true" /></span>
              <p>{activeReply ? 'У этого ответа нет подтверждённых источников.' : 'Здесь появятся фрагменты документов после ответа.'}</p>
            </div>
          )}
        </aside>
      )}
    </div>
  )
}

export function History({ history, onOpen, onDelete }: {
  history: Conversations
  onOpen: (id: string) => void
  onDelete: (id: string) => void
}) {
  const { items, setItems, error, setError, loading, reload } = history
  const [busy, setBusy] = useState<string>()
  async function remove(item: Conversation) {
    if (!window.confirm(`Удалить диалог «${item.title}»?`)) return
    setBusy(item.id)
    setError('')
    try {
      await request<void>(`${endpoint}/${item.id}`, { method: 'DELETE' })
      setItems(existing => existing.filter(value => value.id !== item.id))
      onDelete(item.id)
      reload()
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
