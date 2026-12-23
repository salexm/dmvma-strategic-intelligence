import type { components } from './schema'

export type Schemas = components['schemas']

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details: string[] = [],
  ) {
    super(message)
  }
}

/** Supplies the access token. `renew` is called once after a 401; true means "try again". */
export interface TokenSource {
  token(): Promise<string | null>
  renew(): Promise<boolean>
}

type Value = string | number | boolean | null | undefined
export type Params = Record<string, Value | readonly Value[]>

function queryString(params: Params = {}): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    for (const v of Array.isArray(value) ? value : [value]) {
      if (v !== undefined && v !== null && v !== '') search.append(key, String(v))
    }
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

async function toError(response: Response): Promise<ApiError> {
  try {
    const { error } = (await response.json()) as Schemas['ErrorResponse']
    return new ApiError(response.status, error.code, error.message, error.details)
  } catch {
    return new ApiError(response.status, 'unreadable', 'The server sent an unexpected answer')
  }
}

export class ApiClient {
  constructor(private readonly source: TokenSource | null = null) {}

  get<T>(path: string, params?: Params, signal?: AbortSignal): Promise<T> {
    return this.send<T>('GET', path + queryString(params), undefined, signal)
  }

  post<T>(path: string, body?: unknown): Promise<T> {
    return this.send<T>('POST', path, body)
  }

  private async send<T>(
    method: string,
    path: string,
    body?: unknown,
    signal?: AbortSignal,
    retry = true,
  ): Promise<T> {
    const token = await this.source?.token()
    let response: Response
    try {
      response = await fetch(`${__APP__.api}/api/v1${path}`, {
        method,
        headers: {
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
          ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
        ...(signal ? { signal } : {}),
        credentials: 'omit',
      })
    } catch (error) {
      if (signal?.aborted) throw error
      throw new ApiError(0, 'unreachable', 'The server cannot be reached')
    }
    if (response.status === 401 && retry && this.source && (await this.source.renew())) {
      return this.send<T>(method, path, body, signal, false)
    }
    if (!response.ok) throw await toError(response)
    return (response.status === 204 ? undefined : await response.json()) as T
  }
}
