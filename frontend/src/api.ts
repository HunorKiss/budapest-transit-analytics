import type {
  DelayByLine,
  Overview,
  Route,
  SystemStatus,
  TransitStop,
  Vehicle,
} from './types'

const base = import.meta.env.VITE_API_URL ?? 'http://localhost:8000/api/v1'

async function request<T>(path: string): Promise<T> {
  const response = await fetch(`${base}${path}`)
  if (!response.ok) throw new Error(`API request failed (${response.status})`)
  return response.json() as Promise<T>
}

export const api = {
  overview: () => request<Overview>('/analytics/overview'),
  vehicles: (line?: string) =>
    request<Vehicle[]>(
      `/vehicles${line ? `?line=${encodeURIComponent(line)}` : ''}`,
    ),
  routes: () => request<Route[]>('/routes'),
  stops: () => request<TransitStop[]>('/stops'),
  byLine: (params = '') =>
    request<DelayByLine[]>(
      `/analytics/delays/by-line${params ? `?${params}` : ''}`,
    ),
  byStop: (params = '') =>
    request<DelayByLine[]>(
      `/analytics/delays/by-stop${params ? `?${params}` : ''}`,
    ),
  byHour: (params = '') =>
    request<DelayByLine[]>(
      `/analytics/delays/by-hour${params ? `?${params}` : ''}`,
    ),
  byDate: (params = '') =>
    request<DelayByLine[]>(
      `/analytics/delays/by-date${params ? `?${params}` : ''}`,
    ),
  observations: (params = '') =>
    request<
      {
        trip_id: string | null
        route_id: string | null
        stop_id: string | null
        delay_seconds: number | null
        observed_at: string
      }[]
    >(`/analytics/delays${params ? `?${params}` : ''}`),
  status: () => request<SystemStatus>('/system/data-status'),
  modelStatus: () =>
    request<{
      available: boolean
      reason: string
      observations_required: number
      collected_observations: number
      version?: string
      excluded_vehicle_types?: number[]
      metrics?: Record<string, unknown>
    }>('/predictions/model-status'),
  prediction: (routeId: string, stopId: string, at: string) => {
    const params = new URLSearchParams({ route_id: routeId, at })
    if (stopId) params.set('stop_id', stopId)
    return request<{
      predicted_delay_seconds: number
      route_id: string
      stop_id: string | null
      prediction_for: string
      issued_at: string
      model_version: string
      weather: Record<string, number | null> | null
    }>(`/predictions/delay?${params}`)
  },
  weather: () => request<Record<string, unknown>>('/weather/current'),
}
