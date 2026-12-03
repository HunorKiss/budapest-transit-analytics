export type Vehicle = {
  vehicle_id: string
  route_id: string | null
  trip_id: string | null
  vehicle_type: number | null
  delay_seconds: number | null
  latitude: number
  longitude: number
  bearing: number | null
  speed: number | null
  observed_at: string
}

export type Overview = {
  tracked_vehicles: number
  average_delay_seconds: number | null
  median_delay_seconds: number | null
  delayed_percent: number | null
  observations: number
  last_vehicle_update: string | null
  realtime_stale: boolean
}

export type Route = {
  route_id: string
  short_name: string | null
  long_name: string | null
  route_type: number | null
}
export type TransitStop = {
  stop_id: string
  name: string | null
  latitude: number | null
  longitude: number | null
}
export type DelayByLine = {
  route_id: string
  date?: string
  stop_id?: string
  hour?: number
  average_delay_seconds: number
  median_delay_seconds: number
  value_seconds: number
  sample_count: number
  aggregation?: string
  delayed_percent?: number
  on_time_percent?: number
}
export type SystemStatus = {
  bkk_configured: boolean
  realtime_last_observation: string | null
  realtime_available: boolean
  weather_provider: string
  historical_note: string
  recent_ingestion_runs?: {
    source: string
    status: string
    started_at: string
    finished_at: string | null
    records_count: number
    error: string | null
  }[]
}
