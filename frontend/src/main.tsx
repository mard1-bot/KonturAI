import { useEffect, useRef, useState } from 'react'
import type { DragEvent, FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { Chat, History, Memory, RecentConversations, useConversations } from './assistant'
import { message, request } from './api'
import { Connection } from './connection'
import { Reports } from './reports'
import { locateSource } from './sources'
import type { Source, TextSection } from './sources'
import { ConsolePane, KonturMark, inspectorDrawer, sidebarDrawer, useMedia } from './console'
import {
  ArrowDownToLine, ArrowUpRight, Brain, Check, ClipboardList, CloudUpload, FileSearch, FileText, Files, History as HistoryIcon,
  MessageSquare, Moon, PanelLeft, PanelRight, Search, Settings2, Sun, Trash2, X,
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
  sections: TextSection[]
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

function DocumentLibrary({ source }: { source?: Source }) {
  const input = useRef<HTMLInputElement>(null)
  const dragDepth = useRef(0)
  const preview = useRef<HTMLElement>(null)
  const citationSection = useRef<HTMLElement>(null)
  const citationMark = useRef<HTMLElement>(null)
  const uploadRequest = useRef<AbortController>(null)
  const [documents, setDocuments] = useState<DocumentSummary[]>([])
  const [selectedId, setSelectedId] = useState<string | undefined>(source?.document_id)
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

  const citation = detail && source && detail.id === source.document_id ? locateSource(detail.sections, source) : undefined
  const citationIndex = citation?.index

  useEffect(() => {
    if (citationIndex === undefined || !citationSection.current) return
    citationSection.current.focus({ preventScroll: true })
    const nearest = citationMark.current ?? citationSection.current
    nearest.scrollIntoView({ block: 'center', inline: 'nearest' })
  }, [citationIndex, detail])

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

  useEffect(() => {
    const openingPreview = selectedId !== source?.document_id || (detail && citationIndex === undefined)
    if (selectedId && openingPreview && window.matchMedia(inspectorDrawer).matches) {
      preview.current?.scrollIntoView({ block: 'start' })
    }
  }, [selectedId, source, detail, citationIndex])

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
    <div className="documents-layout">
      <div className="document-library">
        <header className="page-heading">
          <h1>Документы</h1>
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
            <p className="formats">PDF, DOCX, TXT, PNG, JPEG · до 20 МБ</p>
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

        <section className="panel library" aria-labelledby="library-title">
          <div className="panel-header">
            <div className="panel-title"><h2 className="cap" id="library-title">Библиотека</h2><span className="count">{documents.length}</span></div>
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
      </div>
      <section className="preview" ref={preview} aria-labelledby="preview-title">
        <div className={`panel-header${citationIndex === undefined ? '' : ' preview-location'}`}>
          <h2 className="cap" id="preview-title">Предпросмотр</h2>
          {citationIndex !== undefined && detail && <span className="cap">Цитата · {detail.sections[citationIndex].label}</span>}
        </div>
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
                {detail.sections.map((section, index) => {
                  const isCitation = index === citationIndex
                  const match = isCitation ? citation?.match : null
                  return <article className={`text-section${isCitation ? ' cited-section' : ''}`} key={index}
                    ref={isCitation ? citationSection : undefined} tabIndex={isCitation ? -1 : undefined}
                    aria-label={isCitation ? section.label : undefined}>
                    <h4>{section.label}</h4>
                    <p>{match ? <>{section.text.slice(0, match.index)}<mark ref={citationMark}>{match[0]}</mark>
                      {section.text.slice(match.index + match[0].length)}</> : section.text}</p>
                  </article>
                })}
              </div>
            </div>
          )}
      </section>
    </div>
  )
}

const sidebarTools = [
  { id: 'chat', label: 'Чат', icon: MessageSquare },
  { id: 'history', label: 'История', icon: HistoryIcon },
  { id: 'reports', label: 'Отчёты', icon: ClipboardList },
  { id: 'memory', label: 'Память', icon: Brain },
  { id: 'connection', label: 'Подключение', icon: Settings2 },
] as const

type Page = 'documents' | typeof sidebarTools[number]['id']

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
  const [documentSource, setDocumentSource] = useState<Source>()
  const [theme, setTheme] = useState(initialTheme)
  const [desktopSidebar, setDesktopSidebar] = useState(true)
  const [mobileSidebar, setMobileSidebar] = useState(false)
  const [desktopSources, setDesktopSources] = useState(true)
  const [mobileSources, setMobileSources] = useState(false)
  const sidebarIsDrawer = useMedia(sidebarDrawer)
  const sourcesAreDrawer = useMedia(inspectorDrawer)
  const sidebarOpen = sidebarIsDrawer ? mobileSidebar : desktopSidebar
  const sourcesOpen = sourcesAreDrawer ? mobileSources : desktopSources
  const setSidebarOpen = sidebarIsDrawer ? setMobileSidebar : setDesktopSidebar
  const setSourcesOpen = sourcesAreDrawer ? setMobileSources : setDesktopSources
  const sidebarToggle = useRef<HTMLButtonElement>(null)
  const sourcesToggle = useRef<HTMLButtonElement>(null)
  const sourceControl = useRef<HTMLButtonElement>(null)
  const searchField = useRef<HTMLInputElement>(null)
  const history = useConversations()

  useEffect(() => {
    const root = document.documentElement
    root.dataset.theme = theme
    const surface = getComputedStyle(root).getPropertyValue('--act-surface').trim()
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', surface)
    try {
      localStorage.setItem('konturai-theme', theme)
    } catch {
      // The theme still applies for the current session.
    }
  }, [theme])

  useEffect(() => {
    function search(event: KeyboardEvent) {
      if (event.key.toLowerCase() !== 'k' || !(event.ctrlKey || event.metaKey) || event.altKey) return
      event.preventDefault()
      setMobileSources(false)
      setSidebarOpen(true)
      if (searchField.current && !mobileSources) searchField.current.focus()
      else requestAnimationFrame(() => searchField.current?.focus())
    }
    window.addEventListener('keydown', search)
    return () => window.removeEventListener('keydown', search)
  }, [mobileSources, setSidebarOpen])

  function closeSidebar() {
    setSidebarOpen(false)
    requestAnimationFrame(() => sidebarToggle.current?.focus())
  }

  function openSources(control: HTMLButtonElement) {
    sourceControl.current = control
    setSourcesOpen(true)
  }

  function closeSources() {
    setSourcesOpen(false)
    requestAnimationFrame(() => {
      const control = sourceControl.current
      if (control?.isConnected) control.focus()
      else sourcesToggle.current?.focus()
    })
  }

  function navigate(next: Page) {
    if (next === 'documents') setDocumentSource(undefined)
    if (next === 'history') history.reload()
    if (sidebarIsDrawer) closeSidebar()
    setMobileSources(false)
    setPage(next)
  }

  function openDocumentSource(source: Source) {
    navigate('documents')
    setDocumentSource(source)
  }

  function openConversation(id?: string) {
    navigate('chat')
    if (id && id === conversation && page === 'chat') return
    setChatRevision(revision => revision + 1)
    setConversation(id)
  }

  return (
    <div className="shell">
      <header className="topbar">
        <button className="icon-button sidebar-toggle" type="button" ref={sidebarToggle}
          aria-label={sidebarOpen ? 'Скрыть диалоги и разделы' : 'Показать диалоги и разделы'} aria-expanded={sidebarOpen}
          aria-controls={sidebarOpen ? 'console-sidebar' : undefined} onClick={() => setSidebarOpen(!sidebarOpen)}>
          <PanelLeft size={16} aria-hidden="true" />
        </button>
        <div className="brand-group">
          <button className="brand" type="button" onClick={() => navigate('chat')} aria-label="КонтурAI — перейти к чату">
            <KonturMark /><b>КонтурAI</b>
          </button>
          <span className="brand-page"><span aria-hidden="true">/</span> {page === 'documents' ? 'Документы' : sidebarTools.find(item => item.id === page)?.label}</span>
        </div>
        <div className="workspace-bar-actions">
          <button className="workspace-host" type="button" onClick={() => navigate('connection')} title={window.location.host}>
            <span className="host-mark" aria-hidden="true" /><span>{window.location.host}</span>
          </button>
          {page === 'chat' && conversation && <button className="icon-button sources-toggle" type="button" ref={sourcesToggle}
            aria-label="Источники ответа" aria-pressed={sourcesOpen} aria-controls={sourcesOpen ? 'chat-sources' : undefined}
            title="Источники ответа" onClick={event => {
              if (sourcesOpen) {
                sourceControl.current = event.currentTarget
                closeSources()
              } else openSources(event.currentTarget)
            }}>
            <PanelRight size={16} aria-hidden="true" />
          </button>}
          <button className="icon-button" type="button"
            aria-label={theme === 'dark' ? 'Переключить на светлую тему' : 'Переключить на тёмную тему'}
            title={theme === 'dark' ? 'Светлая тема' : 'Тёмная тема'}
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
            {theme === 'dark' ? <Sun size={16} aria-hidden="true" /> : <Moon size={16} aria-hidden="true" />}
          </button>
        </div>
      </header>
      <div className={`console-body${sidebarOpen && !sidebarIsDrawer ? ' with-sidebar' : ''}`}>
        {sidebarOpen && <ConsolePane id="console-sidebar" label="Диалоги и разделы" className="sidebar" drawer={sidebarIsDrawer} onClose={closeSidebar}>
          {sidebarIsDrawer && <button type="button" className="icon-button drawer-close" aria-label="Закрыть боковую панель" onClick={closeSidebar}><X size={16} aria-hidden="true" /></button>}
          <RecentConversations history={history} selected={conversation} searchField={searchField} onOpen={openConversation} onNew={() => openConversation()} />
          <nav className="sidebar-nav" aria-label="Разделы">
            <div className="sidebar-tools">
              {sidebarTools.map(({ id, label, icon: Icon }) => (
                <button key={id} className="icon-button nav-link" type="button" aria-current={page === id ? 'page' : undefined}
                  aria-label={label} title={label} onClick={() => navigate(id)}>
                  <Icon size={16} aria-hidden="true" /><span aria-hidden="true">{label}</span>
                </button>
              ))}
            </div>
            <button className="nav-library" type="button" aria-current={page === 'documents' ? 'page' : undefined}
              onClick={() => navigate('documents')}>
              <span className="library-mark" aria-hidden="true"><Files size={19} /></span>
              <span>Библиотека документов</span>
              <ArrowUpRight size={15} aria-hidden="true" />
            </button>
          </nav>
        </ConsolePane>}
        <main className={`workspace${page === 'chat' || page === 'documents' ? ' workspace-flush' : ''}`}>
          {page === 'chat' && <Chat key={chatRevision} initialId={conversation} onConversation={setConversation}
            onHistoryChange={history.reload} onLibrary={() => navigate('documents')} onSource={openDocumentSource} sourcesOpen={sourcesOpen && Boolean(conversation)} sourceDrawer={sourcesAreDrawer}
            onOpenSources={openSources} onCloseSources={closeSources} />}
          {page === 'documents' && <DocumentLibrary source={documentSource} key={documentSource?.document_id ?? 'library'} />}
          {page === 'history' && <History history={history} onOpen={openConversation} onDelete={id => {
            if (id === conversation) setConversation(undefined)
          }} />}
          {page === 'memory' && <Memory />}
          {page === 'reports' && <Reports onLibrary={() => navigate('documents')} onSource={openDocumentSource} />}
          {page === 'connection' && <Connection />}
        </main>
      </div>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(<App />)
