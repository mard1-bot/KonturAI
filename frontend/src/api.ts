async function check(response: Response) {
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(typeof body.detail === 'string' ? body.detail : 'Не удалось выполнить запрос.')
  }
  return response
}

export async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await check(await fetch(url, { ...options, cache: 'no-store' }))
  return response.status === 204 ? undefined as T : response.json()
}

export function message(error: unknown) {
  return error instanceof Error ? error.message : 'Произошла ошибка.'
}

export function jsonBody(method: string, data: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) }
}

export async function* streamRequest<T>(url: string, options: RequestInit): AsyncGenerator<T> {
  const response = await check(await fetch(url, { ...options, cache: 'no-store' }))
  if (!response.body) throw new Error('Не удалось получить ответ.')
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let remaining = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      const lines = (remaining + value).split('\n')
      remaining = lines.pop() ?? ''
      for (const line of lines) {
        if (line) yield JSON.parse(line) as T
      }
    }
    if (remaining.trim()) yield JSON.parse(remaining) as T
  } catch (error) {
    if (error instanceof SyntaxError) throw new Error('Сервер прислал неполный или повреждённый ответ. Откройте диалог заново и проверьте историю.')
    throw error
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}
