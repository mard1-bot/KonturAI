import { useCallback, useEffect, useRef, useState } from 'react'
import type { RefObject } from 'react'
import { ArrowRight, ArrowUp, ArrowUpRight, Brain, Check, Files, MessageSquareText, Pencil, Plus, Search, Trash2, X } from 'lucide-react'
import { jsonBody, message, request, streamRequest } from './api'
import { ConsolePane, KonturMark } from './console'

type Source = { document_id: string; name: string; label: string; text: string; quote?: string }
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

export function RecentConversations({ history, selected, searchField, onOpen, onNew }: {
  history: Conversations
  selected?: string
  searchField: RefObject<HTMLInputElement | null>
  onOpen: (id: string) => void
  onNew: () => void
}) {
  const [filter, setFilter] = useState('')
  const query = filter.trim().toLocaleLowerCase('ru')
  const visible = history.items.filter(item => item.title.toLocaleLowerCase('ru').includes(query))
  return (
    <section className="recent" aria-labelledby="recent-title">
      <div className="recent-heading">
        <h2 className="cap" id="recent-title">Диалоги</h2>
        <button className="icon-button" type="button" onClick={onNew} aria-label="Новый диалог" title="Новый диалог">
          <Plus size={16} aria-hidden="true" />
        </button>
      </div>
      <div className="search recent-search">
        <Search size={14} aria-hidden="true" />
        <input type="search" ref={searchField} placeholder="Поиск по диалогам" aria-label="Поиск по диалогам" value={filter}
          onChange={event => setFilter(event.target.value)} />
        {filter ? (
          <button className="icon-button search-clear" type="button" aria-label="Очистить поиск" onClick={() => {
            setFilter('')
            searchField.current?.focus()
          }}><X size={13} aria-hidden="true" /></button>
        ) : <kbd aria-hidden="true">Ctrl K</kbd>}
      </div>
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
                aria-label={`Открыть диалог «${item.title}»`} title={item.title} onClick={() => onOpen(item.id)}>
                <span>{item.title}</span>
                <time dateTime={item.updated_at}><MessageSquareText size={11} aria-hidden="true" />{dateFormat.format(new Date(item.updated_at))}</time>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function SourcesPanel({ reply, drawer, onClose, onSource }: {
  reply?: Message
  drawer: boolean
  onClose: () => void
  onSource: (id: string) => void
}) {
  const [index, setIndex] = useState(0)
  const sources = reply?.sources ?? []
  const source = sources[index]
  const documents = new Set(sources.map(item => item.document_id)).size
  return (
    <ConsolePane id="chat-sources" label="Источники ответа" className="source-panel" drawer={drawer} onClose={onClose}>
      <header className="source-panel-heading">
        <h2 className="cap">Источники</h2>
        {sources.length > 0 && <span className="cap source-count"><Check size={12} aria-hidden="true" />Цитат: {sources.length}</span>}
        <button className="icon-button" type="button" aria-label="Закрыть панель источников" onClick={onClose}><X size={15} aria-hidden="true" /></button>
      </header>
      {source ? (
        <>
          <div className="source-graph" role="group" aria-label="Связь ответа с цитатами">
            <span className="graph-origin">Ответ</span>
            <ArrowRight size={13} aria-hidden="true" />
            <span className="graph-documents">{documents} {documents === 1 ? 'документ' : 'документа'}</span>
            <ArrowRight size={13} aria-hidden="true" />
            <div className="graph-nodes">
              {sources.map((item, i) => (
                <button type="button" key={i} aria-label={`Цитата ${i + 1}: ${item.name}`} aria-pressed={i === index}
                  onClick={() => setIndex(i)}>{i + 1}</button>
              ))}
            </div>
          </div>
          <div className="source-caption">
            <span className="cap">Документ</span>
            <button className="mono-link" type="button" onClick={() => onSource(source.document_id)}>Открыть <ArrowUpRight size={13} aria-hidden="true" /></button>
          </div>
          <section className="source-detail" aria-label="Выбранная цитата" aria-live="polite">
            <h3>{source.name}</h3>
            <p className="cap">{source.label}</p>
            <blockquote>{source.quote ?? source.text}</blockquote>
          </section>
          <section className="source-list" aria-labelledby="citations-title">
            <h3 className="cap" id="citations-title">Цитаты ответа</h3>
            <ul>
              {sources.map((item, i) => (
                <li key={i}><button type="button" aria-pressed={i === index} onClick={() => setIndex(i)}>
                  <span>{i + 1}</span><strong title={item.name}>{item.name}</strong><small title={item.label}>{item.label}</small>
                </button></li>
              ))}
            </ul>
          </section>
        </>
      ) : (
        <p className="source-empty">{reply ? 'У этого ответа нет подтверждённых источников.' : 'Здесь появятся цитаты из документов после ответа.'}</p>
      )}
    </ConsolePane>
  )
}

export function Chat({ initialId, onConversation, onHistoryChange, onSource, onLibrary, sourcesOpen, sourceDrawer, onOpenSources, onCloseSources }: {
  initialId?: string
  onConversation: (id?: string) => void
  onHistoryChange: () => void
  onSource: (id: string) => void
  onLibrary: () => void
  sourcesOpen: boolean
  sourceDrawer: boolean
  onOpenSources: (control: HTMLButtonElement) => void
  onCloseSources: () => void
}) {
  const firstConversation = useRef(initialId)
  const activeRequest = useRef<AbortController | null>(null)
  const transcript = useRef<HTMLDivElement>(null)
  const [conversation, setConversation] = useState(initialId)
  const [messages, setMessages] = useState<Message[]>([])
  const [question, setQuestion] = useState('')
  const [pendingQuestion, setPendingQuestion] = useState('')
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const [loading, setLoading] = useState(Boolean(initialId))
  const [selectedReply, setSelectedReply] = useState<number>()
  const latestReply = messages.filter(item => item.role === 'assistant').at(-1)
  const activeReply = messages.find(item => item.id === selectedReply) ?? latestReply
  const welcome = !loading && !messages.length && !pendingQuestion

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
      if (!abort.signal.aborted) onHistoryChange()
      setPendingQuestion('')
      setProgress('')
    }
  }

  return (
    <div className={`chat-layout${sourcesOpen && !sourceDrawer ? ' with-sources' : ''}`}>
      <section className={`chat-canvas${welcome ? ' chat-canvas-welcome' : ''}`} aria-labelledby="chat-title">
        <h1 className="visually-hidden" id="chat-title">Чат</h1>
        {!welcome && <div className="transcript" ref={transcript}>
          <div className="thread" role="log" aria-label="Стенограмма диалога">
            {loading && <p className="panel-message">Открываем диалог…</p>}
            {messages.map(item => item.role === 'user' ? (
              <article className="chat-question" key={item.id}>
                <p className="cap">Вы спросили</p>
                <h2 className="ask">{item.text}</h2>
              </article>
            ) : (
              <article className="chat-reply" key={item.id}>
                <h3 className="cap">Ответ КонтурAI</h3>
                <p className="reply-text">{item.text}</p>
                {conversation && (
                  <div className="answer-exports" role="group" aria-label="Действия с ответом">
                    {item.sources.length > 0 && (
                      <button type="button" className="mono-link" aria-pressed={sourcesOpen && activeReply?.id === item.id}
                        onClick={event => { setSelectedReply(item.id); onOpenSources(event.currentTarget) }}>
                        Источники · {item.sources.length} <ArrowUpRight size={13} aria-hidden="true" />
                      </button>
                    )}
                    {(['docx', 'pdf'] as const).map(format => (
                      <a className="mono-link" key={format} href={`${endpoint}/${conversation}/messages/${item.id}/export/${format}`} download
                        aria-label={`Скачать ответ в ${format.toUpperCase()}`}>{format.toUpperCase()}</a>
                    ))}
                  </div>
                )}
              </article>
            ))}
            {pendingQuestion && <article className="chat-question"><p className="cap">Вы спросили</p><h2 className="ask">{pendingQuestion}</h2></article>}
            {progress && <p className="chat-progress" role="status"><span className="spinner" aria-hidden="true" />{progress}</p>}
          </div>
        </div>}
        <div className="chat-entry">
          {welcome && <header className="chat-welcome">
            <KonturMark />
            <h2>Что хотите узнать?</h2>
          </header>}
          <form className="composer" onSubmit={event => { event.preventDefault(); void send() }}>
            <div className="thread">
              {error && <p className="inline-error" role="alert">{error}</p>}
              <div className="composer-row">
                <textarea aria-label="Вопрос по документам" placeholder="Спросите по документам…" rows={1} maxLength={1600}
                  disabled={Boolean(pendingQuestion) || loading} value={question} onChange={event => setQuestion(event.target.value)}
                  onKeyDown={event => {
                    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
                      event.preventDefault()
                      void send()
                    }
                  }} />
                <div className="composer-actions">
                  {welcome && <button className="composer-library" type="button" aria-label="Открыть библиотеку документов" onClick={onLibrary}>
                    <Files size={16} aria-hidden="true" />Библиотека
                  </button>}
                  <button className="composer-send" type="submit" aria-label="Отправить" title="Отправить (Ctrl + Enter)"
                    disabled={!question.trim() || Boolean(pendingQuestion) || loading}>
                    <ArrowUp size={17} aria-hidden="true" />
                  </button>
                </div>
              </div>
              {!welcome && <div className="composer-foot"><span>Ctrl ↵ отправить</span><span>{window.location.host}</span></div>}
            </div>
          </form>
        </div>
      </section>
      {sourcesOpen && <SourcesPanel key={activeReply?.id} reply={activeReply} drawer={sourceDrawer} onClose={onCloseSources} onSource={onSource} />}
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
