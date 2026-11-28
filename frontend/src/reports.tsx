import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ClipboardList, Plus, Trash2 } from 'lucide-react'
import { jsonBody, message, request, streamRequest } from './api'
import type { Source } from './sources'

type Template = { id: string; label: string; sections: string[] }
type LibraryDocument = { id: string; name: string }
type ReportSummary = { id: string; title: string; template: string; updated_at: string }
type Section = { position: number; title: string; text: string; sources: Source[]; status: 'draft' | 'generated' | 'edited'; revision: number }
type Report = ReportSummary & { document_ids: string[]; sections: Section[] }
type ReportEvent = { type: 'progress' | 'error'; text: string } | { type: 'result'; section: Section }

const endpoint = '/api/reports'
const statusLabel = { draft: 'Пустой', generated: 'Черновик', edited: 'Изменён вручную' }

export function Reports({ onLibrary, onSource }: { onLibrary: () => void; onSource: (source: Source) => void }) {
  const [templates, setTemplates] = useState<Template[]>([])
  const [documents, setDocuments] = useState<LibraryDocument[]>([])
  const [reports, setReports] = useState<ReportSummary[]>([])
  const [report, setReport] = useState<Report>()
  const [edits, setEdits] = useState<Record<number, string>>({})
  const [title, setTitle] = useState('')
  const [template, setTemplate] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState('')
  const [error, setError] = useState('')
  const generation = useRef<AbortController | null>(null)

  useEffect(() => {
    const abort = new AbortController()
    const options = { signal: abort.signal }
    Promise.all([
      request<Template[]>(`${endpoint}/templates`, options),
      request<LibraryDocument[]>('/api/documents', options),
      request<ReportSummary[]>(endpoint, options),
    ]).then(([available, library, saved]) => {
      setTemplates(available)
      setTemplate(available[0]?.id ?? '')
      setDocuments(library)
      setReports(saved)
    }).catch(failure => {
      if (!abort.signal.aborted) setError(message(failure))
    }).finally(() => {
      if (!abort.signal.aborted) setLoading(false)
    })
    return () => { abort.abort(); generation.current?.abort() }
  }, [])

  const dirty = Boolean(report?.sections.some(section => draft(section) !== section.text))
  const canExport = !busy && !dirty && report?.sections.some(section => section.text)
  const currentTemplate = templates.find(item => item.id === template)

  function draft(section: Section) {
    return edits[section.position] ?? section.text
  }

  function accept(report: Report) {
    setReport(report)
    setEdits({})
    setReports(previous => [report, ...previous.filter(item => item.id !== report.id)])
  }

  async function perform(action: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    try { await action() } catch (failure) { setError(message(failure)) } finally { setBusy(false) }
  }

  function create(event: FormEvent) {
    event.preventDefault()
    void perform(async () => {
      const next = await request<Report>(endpoint, jsonBody('POST', { title: title.trim(), template, document_ids: selected }))
      accept(next)
      setTitle('')
      setSelected([])
    })
  }

  function open(id: string) {
    if (report?.id === id) return
    if (dirty && !window.confirm('Открыть другой отчёт и сбросить несохранённые правки?')) return
    void perform(async () => accept(await request<Report>(`${endpoint}/${id}`)))
  }

  function record(section: Section) {
    setReport(current => current && ({
      ...current, sections: current.sections.map(item => item.position === section.position ? section : item),
    }))
    setEdits(previous => {
      const next = { ...previous }
      delete next[section.position]
      return next
    })
  }

  function save(section: Section) {
    if (!report) return
    void perform(async () => record(await request<Section>(
      `${endpoint}/${report.id}/sections/${section.position}`,
      jsonBody('PUT', { text: draft(section), revision: section.revision }),
    )))
  }

  function generate(sections: Section[]) {
    if (!report || !sections.length || busy) return
    if (sections.some(section => section.text) && !window.confirm('Заменить сохранённый раздел новым черновиком?')) return
    void perform(async () => {
      const abort = new AbortController()
      generation.current = abort
      try {
        for (const section of sections) {
          setProgress(`${section.title} — подготовка…`)
          let result: Section | undefined
          for await (const update of streamRequest<ReportEvent>(
            `${endpoint}/${report.id}/sections/${section.position}/generate`,
            { ...jsonBody('POST', { revision: section.revision }), signal: abort.signal },
          )) {
            if (update.type === 'progress') setProgress(`${section.title} — ${update.text}`)
            if (update.type === 'error') throw new Error(`${section.title}. ${update.text}`)
            if (update.type === 'result') result = update.section
          }
          if (!result) throw new Error(`${section.title}. Ответ прервался. Откройте отчёт заново.`)
          record(result)
        }
      } finally {
        generation.current = null
        setProgress('')
      }
    })
  }

  function remove() {
    if (!report || !window.confirm(`Удалить отчёт «${report.title}»?`)) return
    void perform(async () => {
      await request<void>(`${endpoint}/${report.id}`, { method: 'DELETE' })
      setReports(previous => previous.filter(item => item.id !== report.id))
      setReport(undefined)
      setEdits({})
    })
  }

  return <div className="reports-page">
    <header className="page-heading"><h1>Отчёты</h1><p>Собирайте отчёт по выбранным документам и редактируйте разделы перед экспортом.</p></header>
    {error && <p className="inline-error" role="alert">{error}</p>}
    {loading && <p role="status">Загружаем отчёты…</p>}
    {!loading && <div className="reports-layout">
      <aside className="report-library" aria-label="Черновики">
        <button className="secondary button-icon" type="button" disabled={busy} onClick={() => {
          if (dirty && !window.confirm('Создать отчёт и сбросить несохранённые правки?')) return
          setReport(undefined)
          setEdits({})
          setError('')
        }}><Plus size={15} aria-hidden="true" />Новый отчёт</button>
        <ul className="report-list">
          {reports.map(item => <li key={item.id}><button type="button" aria-current={item.id === report?.id ? 'true' : undefined}
            disabled={busy} onClick={() => open(item.id)}><ClipboardList size={15} aria-hidden="true" /><span>{item.title}</span></button></li>)}
        </ul>
      </aside>
      {!report ? <form className="report-form" onSubmit={create}>
        <h2>Новый отчёт</h2>
        <label>Тема <input value={title} maxLength={160} placeholder="Например, сравнение двух редакций регламента" required
          disabled={busy} onChange={event => setTitle(event.target.value)} /></label>
        <label>Шаблон <select value={template} disabled={busy || !templates.length} onChange={event => setTemplate(event.target.value)}>
          {templates.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select></label>
        {currentTemplate && <p className="report-template-details">{currentTemplate.sections.join(' · ')}</p>}
        <fieldset disabled={busy}>
          <legend>Документы <span>{selected.length} из 8</span></legend>
          {documents.length ? <div className="report-documents">
            {documents.map(item => <label key={item.id}>
              <input type="checkbox" checked={selected.includes(item.id)} disabled={selected.length >= 8 && !selected.includes(item.id)}
                onChange={event => setSelected(previous => event.target.checked ? [...previous, item.id] : previous.filter(id => id !== item.id))} />
              <span>{item.name}</span>
            </label>)}
          </div> : <button type="button" className="secondary" onClick={onLibrary}>Открыть библиотеку документов</button>}
        </fieldset>
        <button className="primary" disabled={busy || !title.trim() || !template || selected.length < (template === 'comparison' ? 2 : 1)}>Создать черновик</button>
      </form> : <section className="report-editor" aria-labelledby="report-title">
        <header className="report-editor-heading">
          <div><p className="cap">{templates.find(item => item.id === report.template)?.label ?? 'Отчёт'}</p><h2 id="report-title">{report.title}</h2></div>
          <button type="button" className="icon-button danger" aria-label="Удалить отчёт" disabled={busy} onClick={remove}><Trash2 size={17} /></button>
        </header>
        <p className="report-template-details">{report.document_ids.map(id => documents.find(item => item.id === id)?.name ?? 'Удалённый документ').join(', ')}</p>
        <div className="report-actions">
          <button type="button" className="primary" disabled={busy || dirty || report.sections.every(section => section.text)}
            onClick={() => generate(report.sections.filter(section => !section.text))}>Заполнить пустые разделы</button>
          {canExport && (['docx', 'pdf'] as const).map(format => <a className="secondary" key={format} download
            href={`${endpoint}/${report.id}/export/${format}`} aria-label={`Скачать отчёт в ${format.toUpperCase()}`}>{format.toUpperCase()}</a>)}
          {dirty && <span className="report-template-details">Сохраните правки перед экспортом.</span>}
        </div>
        {progress && <p role="status">{progress}</p>}
        {report.sections.map(section => <article className="report-section" key={section.position}>
          <header><h3><label htmlFor={`report-section-${section.position}`}>{section.title}</label></h3><span className="cap">{statusLabel[section.status]}</span></header>
          <textarea id={`report-section-${section.position}`} value={draft(section)} disabled={busy} maxLength={6000} rows={5}
            onChange={event => setEdits(previous => ({ ...previous, [section.position]: event.target.value }))} />
          <div className="report-actions">
            <button type="button" className="secondary" disabled={busy || draft(section) === section.text} onClick={() => save(section)}>Сохранить</button>
            <button type="button" className="secondary" disabled={busy || draft(section) !== section.text} onClick={() => generate([section])}>
              {section.text ? 'Подготовить заново' : 'Сгенерировать раздел'}
            </button>
          </div>
          {section.sources.length > 0 && <details className="report-sources">
            <summary>{section.status === 'edited' ? 'Источники первоначального черновика' : 'Источники раздела'}</summary>
            {section.sources.map((source, index) => <blockquote key={index}>
              <strong>{source.name} · {source.label}</strong><p>{source.quote ?? source.text}</p>
              <button type="button" className="mono-link" disabled={busy} onClick={() => {
                if (!dirty || window.confirm('Открыть источник и сбросить несохранённые правки?')) onSource(source)
              }}>Открыть фрагмент</button>
            </blockquote>)}
          </details>}
        </article>)}
      </section>}
    </div>}
  </div>
}
