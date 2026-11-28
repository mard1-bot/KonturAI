import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { ArrowUpRight, Laptop, Server } from 'lucide-react'
import { message, request } from './api'

type ConnectionInfo = {
  mode: 'local' | 'server'
  chat_model: string
  embedding_model: string
}

const localAddress = 'http://127.0.0.1:8765'
const baselineModel = 'qwen3:4b-q4_K_M'
const lightweightModel = 'qwen3:1.7b'

function serverAddress(input: string) {
  try {
    const url = new URL(input.trim())
    if (url.protocol === 'https:' && !url.username && !url.password &&
        url.pathname === '/' && !url.search && !url.hash) return url.origin
  } catch {
    // The form displays a single error for invalid addresses.
  }
  return null
}

function recommend(memory: number, threads: number) {
  if (memory >= 16 && threads >= 4) {
    return {
      mode: 'local',
      title: 'Локальный запуск',
      detail: 'Для этой конфигурации начните с модели 4B. Интерфейс, OCR и чат смогут работать на этом компьютере.',
      model: baselineModel,
    }
  }
  return {
    mode: 'server',
    title: 'Подключение к серверу',
    detail: 'Сервер возьмёт на себя OCR, поиск и генерацию. На вашем устройстве достаточно браузера.',
    model: memory >= 8 && threads >= 4 ? lightweightModel : null,
  }
}

export function Connection() {
  const ramEstimate = (navigator as Navigator & { deviceMemory?: number }).deviceMemory
  const threadEstimate = navigator.hardwareConcurrency
  const [ram, setRam] = useState(ramEstimate ? String(ramEstimate) : '')
  const [threads, setThreads] = useState(threadEstimate ? String(threadEstimate) : '')
  const [address, setAddress] = useState('')
  const [addressError, setAddressError] = useState('')
  const [connection, setConnection] = useState<ConnectionInfo>()
  const [connectionError, setConnectionError] = useState('')

  useEffect(() => {
    const abort = new AbortController()
    request<ConnectionInfo>('/api/connection', { signal: abort.signal })
      .then(setConnection)
      .catch(error => { if (!abort.signal.aborted) setConnectionError(message(error)) })
    return () => abort.abort()
  }, [])

  const memory = Number(ram)
  const processors = Number(threads)
  const recommendation = memory >= 1 && memory <= 1024 && processors >= 1 && processors <= 512 &&
    Number.isInteger(processors) ? recommend(memory, processors) : null

  function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const url = serverAddress(address)
    if (url) {
      window.location.assign(url)
    } else {
      setAddressError('Введите полный HTTPS-адрес сервера без логина и пароля.')
    }
  }

  return (
    <>
      <header className="page-heading">
        <h1>Подключение</h1>
        <p>Выберите, где КонтурAI будет обрабатывать документы и запускать модели.</p>
      </header>

      <section className="panel connection-panel" aria-labelledby="active-connection">
        <div className="connection-heading">
          <span className="file-icon">
            {connection?.mode === 'server' ? <Server size={19} aria-hidden="true" /> : <Laptop size={19} aria-hidden="true" />}
          </span>
          <div>
            <h2 id="active-connection">Текущее подключение</h2>
            {connection && <p>{connection.mode === 'server' ? 'Свой сервер' : 'Локальный экземпляр'} · {window.location.host}</p>}
          </div>
        </div>
        {connectionError && <p className="inline-error" role="alert">{connectionError}</p>}
        {connection && (
          <dl className="connection-models">
            <div><dt>Модель чата</dt><dd>{connection.chat_model}</dd></div>
            <div><dt>Модель поиска</dt><dd>{connection.embedding_model}</dd></div>
          </dl>
        )}
      </section>

      <div className="connection-grid">
        <section className="panel connection-panel" aria-labelledby="recommendation-title">
          <h2 id="recommendation-title">Подбор режима</h2>
          <p className="connection-description">Браузер видит только приблизительные характеристики. Укажите фактические значения, если они отличаются.</p>
          <div className="device-fields">
            <label>Оперативная память, ГБ
              <input type="number" min="1" max="1024" step="any" value={ram} onChange={event => setRam(event.target.value)} />
            </label>
            <label>Логические процессоры
              <input type="number" min="1" max="512" value={threads} onChange={event => setThreads(event.target.value)} />
            </label>
          </div>
          <div className="device-recommendation" role="status">
            {recommendation ? (
              <>
                <h3>{recommendation.title}</h3>
                <p>{recommendation.detail}</p>
                {recommendation.model && (
                  <>
                    <p>{recommendation.mode === 'local' ? 'Модель для начала' : 'Если запускаете локально, попробуйте облегчённую модель'}</p>
                    <code>{recommendation.model}</code>
                    <details>
                      <summary>Настроить локальную модель</summary>
                      <p>В папке локальной установки задайте модель в файле <code>.env</code> и загрузите её по инструкции запуска.</p>
                      <code>KONTURAI_CHAT_MODEL={recommendation.model}</code>
                    </details>
                  </>
                )}
              </>
            ) : <p>Укажите объём памяти и число логических процессоров, чтобы получить рекомендацию.</p>}
          </div>
        </section>

        <section className="panel connection-panel" aria-labelledby="server-title">
          <h2 id="server-title">Свой сервер</h2>
          <p className="connection-description">Введите адрес, который выдал администратор. Нужна доступность сервера по локальной сети, VPN или интернету.</p>
          <form className="server-form" onSubmit={connect}>
            <label htmlFor="server-address">HTTPS-адрес</label>
            <input id="server-address" type="text" inputMode="url" autoComplete="off" spellCheck={false}
              placeholder="https://konturai.example:8765" value={address} onChange={event => {
                setAddress(event.target.value)
                setAddressError('')
              }} required aria-invalid={Boolean(addressError)} aria-describedby={addressError ? 'server-address-error' : undefined} />
            {addressError && <p className="inline-error" id="server-address-error" role="alert">{addressError}</p>}
            <button type="submit" className="primary button-icon">Открыть сервер <ArrowUpRight size={16} aria-hidden="true" /></button>
          </form>
          <div className="local-connection">
            <a href={localAddress} className="connection-link">Открыть локальный КонтурAI <ArrowUpRight size={15} aria-hidden="true" /></a>
            <p>Локальный адрес доступен, когда приложение запущено на этом устройстве.</p>
          </div>
        </section>
      </div>
    </>
  )
}
