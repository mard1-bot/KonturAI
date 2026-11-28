import { useEffect, useRef, useState } from 'react'
import type { DragEvent, FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { Chat, History, Memory, RecentConversations, useConversations } from './assistant'
import { message, request } from './api'
import { Connection } from './connection'
import {
  ArrowDownToLine, Check, CloudUpload, FileSearch, FileText, Files, HardDrive, History as HistoryIcon, Brain, MessageSquare,
  Moon, Search, Settings2, ShieldCheck, Sun, Trash2, X,
} from 'lucide-react'
import './styles.css'

type DocumentSummary = {
  id: string
  name: string
  kind: 'TXT' | 'DOCX' | 'PDF' | 'PNG' | 'JPG' | 'JPEG'
  size_bytes: number
  created_at: string
  skipped_pages: number
}

type DocumentDetail = DocumentSummary & {
  sections: { label: string; text: string }[]
}

type UploadStatus = {
  id: string
  status: 'queued' | 'processing' | 'completed' | 'failed'
  document_id?: string
  error?: string
}

const dateFormat = new Intl.DateTimeFormat('ru', { dateStyle: 'medium' })
const sizeFormat = new Intl.NumberFormat('ru', { maximumFractionDigits: 1 })

function formatSize(bytes: number) {
  if (bytes >= 1024 ** 2) return `${sizeFormat.format(bytes / 1024 ** 2)} МБ`
  if (bytes >= 1024) return `${sizeFormat.format(bytes / 1024)} КБ`
  return `${bytes} Б`
}

function DocumentLibrary({ initialId }: { initialId?: string }) {
  const input = useRef<HTMLInputElement>(null)
  const dragDepth = useRef(0)
  const uploadRequest = useRef<AbortController>(null)
  const [documents, setDocuments] = useState<DocumentSummary[]>([])
  const [selectedId, setSelectedId] = useState<string | undefined>(initialId)
  const [detail, setDetail] = useState<DocumentDetail>()
  const [filter, setFilter] = useState('')
  const [dragging, setDragging] = useState(false)
  const [loading, setLoading] = useState(true)
  const [listAttempt, setListAttempt] = useState(0)
  const [uploading, setUploading] = useState(false)
  const [uploadStage, setUploadStage] = useState('')
  const [deleting, setDeleting] = useState(false)
  const [listError, setListError] = useState('')
  const [detailError, setDetailError] = useState('')
  const [notice, setNotice] = useState<{ text: string; error?: boolean }>()

  useEffect(() => () => uploadRequest.current?.abort(), [])

  useEffect(() => {
    const abort = new AbortController()
    request<DocumentSummary[]>('/api/documents', { signal: abort.signal })
      .then(setDocuments)
      .catch(error => { if (!abort.signal.aborted) setListError(message(error)) })
      .finally(() => { if (!abort.signal.aborted) setLoading(false) })
    return () => abort.abort()
  }, [listAttempt])

  useEffect(() => {
    if (!selectedId) return
    const abort = new AbortController()
    request<DocumentDetail>(`/api/documents/${selectedId}`, { signal: abort.signal })
      .then(setDetail)
      .catch(error => { if (!abort.signal.aborted) setDetailError(message(error)) })
    return () => abort.abort()
  }, [selectedId])

  function select(id: string | undefined) {
    if (id === selectedId) return
    setDetail(undefined)
    setDetailError('')
    setSelectedId(id)
  }

  async function upload(file: File) {
    if (uploadRequest.current || loading || deleting) return
    const abort = new AbortController()
    uploadRequest.current = abort
    setUploadStage('Загрузка…')
    setNotice(undefined)
    setUploading(true)
    const data = new FormData()
    data.append('file', file)
    try {
      let upload = await request<UploadStatus>('/api/uploads', { method: 'POST', body: data, signal: abort.signal })
      while (!abort.signal.aborted && (upload.status === 'queued' || upload.status === 'processing')) {
        setUploadStage(upload.status === 'queued' ? 'В очереди…' : 'Извлекаем текст…')
        await new Promise(resolve => window.setTimeout(resolve, 450))
        upload = await request<UploadStatus>(`/api/uploads/${upload.id}`, { signal: abort.signal })
      }
      if (abort.signal.aborted) return
      if (!upload.document_id) throw new Error(upload.error || 'Не удалось завершить загрузку.')
      const document = await request<DocumentDetail>(`/api/documents/${upload.document_id}`, { signal: abort.signal })
      setDocuments(previous => [document, ...previous])
      setFilter('')
      select(document.id)
      setNotice({ text: 'Документ добавлен.' })
      if (listError) {
        setLoading(true)
        setListError('')
        setListAttempt(previous => previous + 1)
      }
    } catch (error) {
      if (!abort.signal.aborted) setNotice({ text: message(error), error: true })
    } finally {
      uploadRequest.current = null
      if (!abort.signal.aborted) setUploading(false)
    }
  }

  function drop(event: DragEvent<HTMLElement>) {
    event.preventDefault()
    dragDepth.current = 0
    setDragging(false)
    const { files } = event.dataTransfer
    if (files.length > 1) {
      setNotice({ text: 'Добавляйте по одному файлу.', error: true })
    } else if (files[0]) {
      void upload(files[0])
    }
  }

  async function remove(document: DocumentDetail) {
    if (!window.confirm(`Удалить «${document.name}» из библиотеки?`)) return
    setDeleting(true)
    setNotice(undefined)
    try {
      await request<void>(`/api/documents/${document.id}`, { method: 'DELETE' })
      setDocuments(previous => previous.filter(item => item.id !== document.id))
      select(undefined)
      setNotice({ text: 'Документ удалён.' })
    } catch (error) {
      setNotice({ text: message(error), error: true })
    } finally {
      setDeleting(false)
    }
  }

  const visible = documents.filter(document =>
    document.name.toLocaleLowerCase('ru').includes(filter.trim().toLocaleLowerCase('ru')),
  )

  return (
    <>
      <header className="page-heading">
        <h1>Документы</h1>
        <p>Добавляйте документы и проверяйте извлечённый текст.</p>
      </header>

      <section
        className={`upload-area${dragging ? ' is-dragging' : ''}`}
        aria-label="Добавление документа"
        onDragEnter={event => {
          event.preventDefault()
          if (event.dataTransfer.types.includes('Files')) {
            dragDepth.current += 1
            setDragging(true)
          }
        }}
        onDragOver={event => event.preventDefault()}
        onDragLeave={() => {
          if (dragDepth.current > 0) dragDepth.current -= 1
          if (dragDepth.current === 0) setDragging(false)
        }}
        onDrop={drop}
      >
        <div className="upload-icon"><CloudUpload size={25} aria-hidden="true" /></div>
        <div className="upload-copy">
          <h2>Добавить документ</h2>
          <p>Перетащите файл сюда или выберите его на устройстве.</p>
          <div className="formats"><span>PDF</span><span>DOCX</span><span>TXT</span><span>PNG</span><span>JPEG</span><span className="limit">До 20 МБ</span></div>
        </div>
        <input
          type="file"
          ref={input}
          hidden
          accept=".txt,.docx,.pdf,.png,.jpg,.jpeg"
          onChange={event => {
            const file = event.currentTarget.files?.[0]
            event.currentTarget.value = ''
            if (file) void upload(file)
          }}
        />
        <button className="primary" disabled={uploading || loading || deleting} onClick={() => input.current?.click()}>
          {uploading ? uploadStage : 'Выбрать файл'}
        </button>
      </section>

      {notice && (
        <div className={`notice${notice.error ? ' error' : ''}`} role={notice.error ? 'alert' : 'status'}>
          {!notice.error && <Check size={16} aria-hidden="true" />}{notice.text}
          <button className="icon-button" aria-label="Закрыть уведомление" onClick={() => setNotice(undefined)}><X size={16} /></button>
        </div>
      )}

      <div className="panels">
        <section className="panel library" aria-labelledby="library-title">
          <div className="panel-header">
            <div className="panel-title"><h2 id="library-title">Библиотека</h2><span className="count">{documents.length}</span></div>
            <form className="search" role="search" onSubmit={(event: FormEvent) => event.preventDefault()}>
              <Search size={17} aria-hidden="true" />
              <input aria-label="Поиск по названию" placeholder="Поиск по названию" type="search" value={filter} onChange={event => setFilter(event.target.value)} />
            </form>
          </div>
          {loading ? <p className="panel-message" role="status">Загружаем документы…</p> : listError ? (
            <div className="panel-message" role="alert">
              <p>{listError}</p>
              <button className="secondary" onClick={() => {
                setLoading(true)
                setListError('')
                setListAttempt(previous => previous + 1)
              }}>Повторить</button>
            </div>
          ) : visible.length ? (
            <ul className="document-list">
              {visible.map(document => (
                <li key={document.id}>
                  <button
                    className="document-row"
                    aria-pressed={selectedId === document.id}
                    disabled={deleting}
                    onClick={() => select(document.id)}
                  >
                    <span className="file-icon"><FileText size={19} aria-hidden="true" /></span>
                    <span className="file-info">
                      <strong>{document.name}</strong>
                      <span>{document.kind} · {formatSize(document.size_bytes)} · {dateFormat.format(new Date(document.created_at))}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <div className="panel-empty">
              <span className="empty-icon"><Files size={24} aria-hidden="true" /></span>
              <strong>{documents.length ? 'Совпадений нет' : 'Библиотека пуста'}</strong>
              <p>{documents.length ? 'Попробуйте изменить поисковый запрос.' : 'Загрузите первый документ, чтобы увидеть его здесь.'}</p>
            </div>
          )}
        </section>

        <section className="panel preview" aria-labelledby="preview-title">
          <div className="panel-header"><h2 id="preview-title">Предпросмотр</h2></div>
          {!selectedId ? (
            <div className="panel-empty">
              <span className="empty-icon"><FileSearch size={24} aria-hidden="true" /></span>
              <strong>Документ не выбран</strong>
              <p>Выберите файл из библиотеки, чтобы просмотреть текст.</p>
            </div>
          ) : detailError ? <p className="panel-message" role="alert">{detailError}</p>
            : !detail ? <p className="panel-message" role="status">Открываем документ…</p>
            : (
              <div className="preview-body">
                <div className="preview-toolbar">
                  <h3>{detail.name}</h3>
                  <div className="actions">
                    <a className="icon-button" href={`/api/documents/${detail.id}/download`} download aria-label="Скачать оригинал" title="Скачать оригинал">
                      <ArrowDownToLine size={18} aria-hidden="true" />
                    </a>
                    <button className="icon-button danger" disabled={deleting || uploading} onClick={() => void remove(detail)} aria-label="Удалить документ" title="Удалить документ">
                      <Trash2 size={18} aria-hidden="true" />
                    </button>
                  </div>
                </div>
                {detail.skipped_pages > 0 && <p className="page-note">Страниц без извлечённого текста: {detail.skipped_pages}.</p>}
                <div className="sections">
                  {detail.sections.map((section, index) => (
                    <article className="text-section" key={index}>
                      <h4>{section.label}</h4>
                      <p>{section.text}</p>
                    </article>
                  ))}
                </div>
              </div>
            )}
        </section>
      </div>
    </>
  )
}

const navigation = [
  { id: 'chat', label: 'Чат', icon: MessageSquare },
  { id: 'documents', label: 'Документы', icon: Files },
  { id: 'history', label: 'История', icon: HistoryIcon },
  { id: 'memory', label: 'Память', icon: Brain },
  { id: 'connection', label: 'Подключение', icon: Settings2 },
] as const

type Page = typeof navigation[number]['id']

function initialTheme() {
  try {
    return localStorage.getItem('konturai-theme') === 'dark' ? 'dark' : 'light'
  } catch {
    return 'light'
  }
}

function App() {
  const [page, setPage] = useState<Page>('chat')
  const [conversation, setConversation] = useState<string>()
  const [chatRevision, setChatRevision] = useState(0)
  const [documentId, setDocumentId] = useState<string>()
  const [theme, setTheme] = useState(initialTheme)
  const history = useConversations()

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try {
      localStorage.setItem('konturai-theme', theme)
    } catch {
      // The theme still applies for the current session.
    }
  }, [theme])

  function navigate(next: Page) {
    if (next === 'documents') setDocumentId(undefined)
    if (next === 'history') history.reload()
    setPage(next)
  }

  function openConversation(id?: string) {
    if (id && id === conversation && page === 'chat') return
    setChatRevision(revision => revision + 1)
    setConversation(id)
    setPage('chat')
  }

  const startConversation = () => openConversation()

  return (
    <div className="shell">
      <header className="topbar">
        <button className="brand" type="button" onClick={() => navigate('chat')} aria-label="КонтурAI — перейти к чату">
          <span className="brand-mark" aria-hidden="true"><span /><span /></span>
          <span>Контур<span className="brand-accent">AI</span></span>
        </button>
        <div className="workspace-bar-actions">
          <span className="workspace-host" title={window.location.host}><HardDrive size={15} aria-hidden="true" />{window.location.host}</span>
          <button className="icon-button theme-toggle" type="button"
            aria-label={theme === 'dark' ? 'Переключить на светлую тему' : 'Переключить на тёмную тему'}
            title={theme === 'dark' ? 'Светлая тема' : 'Тёмная тема'}
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
            {theme === 'dark' ? <Sun size={18} aria-hidden="true" /> : <Moon size={18} aria-hidden="true" />}
          </button>
        </div>
      </header>
      <aside className="sidebar" aria-label="Рабочее пространство">
        <nav className="sidebar-body" aria-label="Разделы">
          {navigation.map(({ id, label, icon: Icon }) => (
            <button key={id} className="nav-link" type="button" aria-current={page === id ? 'page' : undefined} onClick={() => navigate(id)}>
              <Icon size={17} aria-hidden="true" />{label}
            </button>
          ))}
        </nav>
        <RecentConversations history={history} selected={conversation} onOpen={openConversation} onNew={startConversation} />
        <div className="sidebar-footer">
          <span className="shield"><ShieldCheck size={18} aria-hidden="true" /></span>
          <div><strong>Хранилище КонтурAI</strong><span>Данные текущего экземпляра</span></div>
        </div>
      </aside>
      <main className="workspace">
        <div className={`workspace-inner${page === 'chat' ? ' is-chat' : ''}`}>
          {page === 'chat' && <Chat key={chatRevision} initialId={conversation} onConversation={setConversation}
            onHistoryChange={history.reload} onNew={startConversation} onSource={id => {
              setDocumentId(id)
              setPage('documents')
            }} />}
          {page === 'documents' && <DocumentLibrary initialId={documentId} key={documentId ?? 'library'} />}
          {page === 'history' && <History history={history} onOpen={openConversation} onDelete={id => {
            if (id === conversation) setConversation(undefined)
          }} />}
          {page === 'memory' && <Memory />}
          {page === 'connection' && <Connection />}
        </div>
      </main>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(<App />)
