import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  Activity,
  AlertTriangle,
  ArrowDownRight,
  ArrowUpRight,
  BusFront,
  CalendarDays,
  ChevronDown,
  CircleHelp,
  CloudSun,
  Database,
  LayoutDashboard,
  Map as MapIcon,
  Menu,
  Search,
  Settings2,
  TrainFront,
  TramFront,
  TrendingUp,
  Waves,
  X,
} from 'lucide-react'
import { api } from './api'
import type {
  DelayByLine,
  Overview,
  Route,
  SystemStatus,
  TransitStop,
  Vehicle,
} from './types'
import {
  CircleMarker,
  MapContainer,
  Popup,
  TileLayer,
  ZoomControl,
} from 'react-leaflet'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'

type Page =
  | 'Overview'
  | 'Live Map'
  | 'Analytics'
  | 'Heatmaps'
  | 'Predictions'
  | 'Data Sources'
const pages: { name: Page; icon: typeof LayoutDashboard }[] = [
  { name: 'Overview', icon: LayoutDashboard },
  { name: 'Live Map', icon: MapIcon },
  { name: 'Analytics', icon: TrendingUp },
  { name: 'Heatmaps', icon: Waves },
  { name: 'Predictions', icon: Activity },
  { name: 'Data Sources', icon: Database },
]

function useData<T>(key: string, query: () => Promise<T>, interval = 30_000) {
  return useQuery({
    queryKey: [key],
    queryFn: query,
    refetchInterval: interval,
  })
}

function Empty({ title, detail }: { title: string; detail: string }) {
  return (
    <div className="empty">
      <span className="empty-icon">
        <CircleHelp size={18} />
      </span>
      <strong>{title}</strong>
      <p>{detail}</p>
    </div>
  )
}

function MapView({
  vehicles,
  routes,
  stops = [],
  full = false,
}: {
  vehicles: Vehicle[]
  routes: Route[]
  stops?: TransitStop[]
  full?: boolean
}) {
  const routeNames = useMemo(
    () => new Map(routes.map((r) => [r.route_id, r.short_name || r.route_id])),
    [routes],
  )
  const routeTypes = useMemo(
    () => new Map(routes.map((r) => [r.route_id, r.route_type])),
    [routes],
  )
  const lineType = (routeId: string | null) => {
    const type = routeId ? routeTypes.get(routeId) : undefined
    if (type === 0) return 'Tram'
    if (type === 1) return 'Metro'
    if (type === 11) return 'Trolleybus'
    if (type === 2) return 'Train'
    if (type === 3) return 'Bus'
    return 'Other'
  }
  const colorFor = (routeId: string | null) =>
    ({
      Tram: '#e5b76b',
      Metro: '#9e8be0',
      Trolleybus: '#86b7e8',
      Train: '#db91b5',
      Bus: '#79e3d3',
      Other: '#aab3c1',
    })[lineType(routeId)]
  return (
    <div className={`map-wrap ${full ? 'map-full' : ''}`}>
      <MapContainer
        center={[47.4979, 19.0402]}
        zoom={12}
        zoomControl={false}
        scrollWheelZoom
        className="map"
      >
        <TileLayer
          attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
          url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
        />
        <ZoomControl position="bottomright" />
        {stops
          .filter((stop) => stop.latitude !== null && stop.longitude !== null)
          .map((stop) => (
            <CircleMarker
              key={stop.stop_id}
              center={[stop.latitude!, stop.longitude!]}
              radius={3}
              pathOptions={{
                color: '#7892ae',
                weight: 1,
                fillColor: '#c0d0df',
                fillOpacity: 0.75,
              }}
            >
              <Popup>
                <div className="map-popup">
                  <b>{stop.name || stop.stop_id}</b>
                  <span>Stop {stop.stop_id}</span>
                </div>
              </Popup>
            </CircleMarker>
          ))}
        {vehicles.map((vehicle) => (
          <CircleMarker
            key={`${vehicle.vehicle_id}-${vehicle.observed_at}`}
            center={[vehicle.latitude, vehicle.longitude]}
            radius={7}
            pathOptions={{
              color: '#0e1118',
              weight: 2,
              fillColor: colorFor(vehicle.route_id),
              fillOpacity: 1,
            }}
          >
            <Popup>
              <div className="map-popup">
                <b>
                  Line{' '}
                  {vehicle.route_id
                    ? routeNames.get(vehicle.route_id) || vehicle.route_id
                    : 'Unknown'}
                </b>
                <span>
                  {lineType(vehicle.route_id)} · Vehicle {vehicle.vehicle_id}
                </span>
                <span>Trip {vehicle.trip_id || 'Not matched'}</span>
                <span>
                  {new Date(vehicle.observed_at).toLocaleTimeString('en-GB')}
                </span>
                <small>
                  {vehicle.delay_seconds == null
                    ? 'Delay unavailable'
                    : `Reported delay ${(vehicle.delay_seconds / 60).toFixed(1)} min`}
                </small>
              </div>
            </Popup>
          </CircleMarker>
        ))}
      </MapContainer>
      <div className="map-attribution">BKK · CC BY 4.0</div>
    </div>
  )
}

function Metric({
  label,
  value,
  suffix,
  icon: Icon,
  trend,
  tone = '',
}: {
  label: string
  value: string
  suffix?: string
  icon: typeof BusFront
  trend?: string
  tone?: string
}) {
  return (
    <article className="metric card">
      <div className="metric-top">
        <span>{label}</span>
        <span className={`metric-icon ${tone}`}>
          <Icon size={17} />
        </span>
      </div>
      <div className="metric-value">
        {value}
        <small>{suffix}</small>
      </div>
      <div className="metric-foot">
        {trend && (
          <span className="metric-trend">
            <ArrowDownRight size={14} />
            {trend}
          </span>
        )}
        <span>From collected observations</span>
      </div>
    </article>
  )
}

function App() {
  const [page, setPage] = useState<Page>('Overview')
  const [selectedLine, setSelectedLine] = useState('')
  const [selectedType, setSelectedType] = useState('')
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const overview = useData<Overview>('overview', api.overview)
  const routes = useData<Route[]>('routes', api.routes, 300_000)
  const stops = useData<TransitStop[]>('stops', api.stops, 300_000)
  const vehicles = useData<Vehicle[]>(
    'vehicles',
    () => api.vehicles(selectedLine || undefined),
    15_000,
  )
  const byLine = useData<DelayByLine[]>('by-line', api.byLine)
  const status = useData<SystemStatus>('status', api.status)
  const model = useData('model-status', api.modelStatus, 300_000)
  const weather = useData('weather', api.weather, 300_000)
  const vehicleRows = vehicles.data || []
  const routeRows = routes.data || []
  const visibleVehicles = vehicleRows.filter((vehicle) => {
    const type = routeRows.find(
      (route) => route.route_id === vehicle.route_id,
    )?.route_type
    const category =
      type === 0
        ? 'Tram'
        : type === 1
          ? 'Metro'
          : type === 11
            ? 'Trolleybus'
            : type === 2
              ? 'Train'
              : type === 3
                ? 'Bus'
                : 'Other'
    return !selectedType || category === selectedType
  })
  const data = overview.data
  const nav = (name: Page) => {
    setPage(name)
    setSidebarOpen(false)
  }
  const apiDown = overview.isError

  return (
    <div className="app-shell">
      <aside className={`sidebar ${sidebarOpen ? 'sidebar-open' : ''}`}>
        <div className="brand">
          <div className="brand-symbol">
            <Waves size={20} />
          </div>
          <div>
            <strong>
              TRANSIT<span>ATLAS</span>
            </strong>
            <small>BUDAPEST, HUNGARY</small>
          </div>
          <button
            className="mobile-close"
            onClick={() => setSidebarOpen(false)}
            aria-label="Close navigation"
          >
            <X size={18} />
          </button>
        </div>
        <div className="workspace">
          <span className="workspace-mark">B</span>
          <span>
            <b>Budapest</b>
            <small>Transit network</small>
          </span>
          <ChevronDown size={15} />
        </div>
        <p className="nav-label">WORKSPACE</p>
        <nav>
          {pages.map(({ name, icon: Icon }) => (
            <button
              key={name}
              className={`nav-item ${page === name ? 'active' : ''}`}
              onClick={() => nav(name)}
            >
              <Icon size={17} />
              <span>{name}</span>
              {name === 'Live Map' && (
                <i
                  className={
                    status.data?.realtime_available ? 'live-dot' : 'idle-dot'
                  }
                />
              )}
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div className="source-mini">
            <div className="source-mini-head">
              <span className="status-dot" />
              <b>System status</b>
              <span className="status-good">
                {status.data?.bkk_configured ? 'Connected' : 'Setup needed'}
              </span>
            </div>
            <p>
              {status.data?.bkk_configured
                ? 'BKK feed connection is configured.'
                : 'Add a BKK key to receive live vehicles.'}
            </p>
            <button onClick={() => nav('Data Sources')}>
              View data sources <ArrowUpRight size={13} />
            </button>
          </div>
          <button className="profile">
            <span className="avatar">H</span>
            <span>
              <b>Transit analyst</b>
              <small>Local workspace</small>
            </span>
            <Settings2 size={16} />
          </button>
        </div>
      </aside>
      {sidebarOpen && (
        <button
          className="scrim"
          onClick={() => setSidebarOpen(false)}
          aria-label="Close menu"
        />
      )}
      <main className="main-area">
        <header className="topbar">
          <button
            className="mobile-menu"
            onClick={() => setSidebarOpen(true)}
            aria-label="Open navigation"
          >
            <Menu size={19} />
          </button>
          <div className="breadcrumbs">
            <span>Budapest</span>
            <span className="crumb-slash">/</span>
            <b>{page}</b>
          </div>
          <div className="top-actions">
            <span className="date-pill">
              <CalendarDays size={15} />{' '}
              {new Intl.DateTimeFormat('en-GB', {
                timeZone: 'Europe/Budapest',
                day: '2-digit',
                month: 'short',
                year: 'numeric',
              }).format(new Date())}
            </span>
            <span
              className={`connection ${status.data?.realtime_available ? 'connected' : ''}`}
            >
              <i />
              {status.data?.realtime_available
                ? 'Realtime active'
                : 'Awaiting feed'}
            </span>
            <button className="icon-button" aria-label="Search">
              <Search size={18} />
            </button>
          </div>
        </header>
        <div className="content">
          {page === 'Overview' && (
            <>
              <div className="page-heading">
                <div>
                  <div className="eyebrow">
                    <span className="eyebrow-mark">01</span> NETWORK OVERVIEW
                  </div>
                  <h1>
                    Good afternoon<span className="heading-period">.</span>
                  </h1>
                  <p>A clear view of what’s moving across Budapest today.</p>
                </div>
                <div className="heading-aside">
                  <span className="live-indicator">
                    <i /> LIVE NETWORK
                  </span>
                  <small>
                    Last sync{' '}
                    {data?.last_vehicle_update
                      ? new Date(data.last_vehicle_update).toLocaleTimeString(
                          'en-GB',
                          {
                            timeZone: 'Europe/Budapest',
                            hour: '2-digit',
                            minute: '2-digit',
                          },
                        )
                      : '—'}
                  </small>
                </div>
              </div>
              {apiDown && (
                <div className="notice notice-error">
                  <AlertTriangle size={16} /> API unavailable. Start the backend
                  to load transit observations.
                </div>
              )}
              {!status.data?.bkk_configured && (
                <div className="notice">
                  <AlertTriangle size={16} />
                  <span>
                    <b>BKK feed not configured.</b> Add your API key to{' '}
                    <code>.env</code>; the dashboard will show real observations
                    once collection starts.
                  </span>
                  <button onClick={() => nav('Data Sources')}>
                    Setup guide <ArrowUpRight size={14} />
                  </button>
                </div>
              )}
              <section className="metrics-grid">
                <Metric
                  label="Vehicles on the move"
                  value={data ? String(data.tracked_vehicles) : '—'}
                  icon={BusFront}
                  tone="mint"
                  trend={
                    data?.realtime_stale ? 'No recent feed' : 'Live positions'
                  }
                />
                <Metric
                  label="Average delay"
                  value={
                    data?.average_delay_seconds == null
                      ? '—'
                      : (data.average_delay_seconds / 60).toFixed(1)
                  }
                  suffix={data?.average_delay_seconds == null ? '' : ' min'}
                  icon={Activity}
                  tone="gold"
                />
                <Metric
                  label="Delayed services"
                  value={
                    data?.delayed_percent == null
                      ? '—'
                      : `${data.delayed_percent.toFixed(0)}%`
                  }
                  icon={TrendingUp}
                  tone="rose"
                />
                <Metric
                  label="Delay observations"
                  value={data ? data.observations.toLocaleString('en-GB') : '—'}
                  icon={Waves}
                  tone="blue"
                />
              </section>
              <section className="dashboard-grid">
                <article className="card map-card">
                  <div className="card-header">
                    <div>
                      <div className="section-kicker">NETWORK PULSE</div>
                      <h2>Live vehicle map</h2>
                    </div>
                    <div className="card-head-actions">
                      <span className="tiny-status">
                        <i />{' '}
                        {vehicleRows.length
                          ? `${vehicleRows.length} vehicles`
                          : 'No active vehicles'}
                      </span>
                      <button
                        className="text-button"
                        onClick={() => nav('Live Map')}
                      >
                        Explore map <ArrowUpRight size={14} />
                      </button>
                    </div>
                  </div>
                  <MapView vehicles={vehicleRows} routes={routeRows} />
                </article>
                <article className="card line-card">
                  <div className="card-header">
                    <div>
                      <div className="section-kicker">SERVICE HEALTH</div>
                      <h2>Lines to watch</h2>
                    </div>
                    <button
                      className="more-button"
                      onClick={() => nav('Analytics')}
                    >
                      View all <ArrowUpRight size={14} />
                    </button>
                  </div>
                  <LineList
                    data={byLine.data || []}
                    loading={byLine.isLoading}
                  />
                  <div className="card-bottom-note">
                    <span>Updated from stored delay records</span>
                    <span className="help-dot">?</span>
                  </div>
                </article>
              </section>
              <section className="bottom-grid">
                <article className="card trend-card">
                  <div className="card-header">
                    <div>
                      <div className="section-kicker">REALTIME COVERAGE</div>
                      <h2>Collection status</h2>
                    </div>
                    <span className="updated-label">Polling every 15 sec</span>
                  </div>
                  <div className="coverage-row">
                    <div className="coverage-ring">
                      <span>{data?.tracked_vehicles ?? '—'}</span>
                      <small>tracked</small>
                    </div>
                    <div className="coverage-copy">
                      <strong>
                        {data?.realtime_stale
                          ? 'Waiting for fresh positions'
                          : 'Live collection is running'}
                      </strong>
                      <p>
                        {data?.last_vehicle_update
                          ? `Latest vehicle timestamp ${new Date(data.last_vehicle_update).toLocaleString('en-GB')}`
                          : 'Vehicle snapshots will appear here after the collector starts.'}
                      </p>
                      <button
                        className="inline-link"
                        onClick={() => nav('Data Sources')}
                      >
                        Collection details <ArrowUpRight size={13} />
                      </button>
                    </div>
                  </div>
                </article>
                <article className="card weather-card">
                  <div className="card-header">
                    <div>
                      <div className="section-kicker">BUDAPEST · HOURLY</div>
                      <h2>Weather conditions</h2>
                    </div>
                    <CloudSun size={19} className="weather-icon" />
                  </div>
                  {weather.data && typeof weather.data.current === 'object' ? (
                    <div className="weather-reading">
                      <span>
                        {String(
                          (weather.data.current as Record<string, unknown>)
                            .temperature_2m ?? '—',
                        )}
                        °
                      </span>
                      <div>
                        <b>Current conditions</b>
                        <small>Open-Meteo forecast</small>
                      </div>
                    </div>
                  ) : (
                    <div className="weather-unavailable">
                      Weather summary appears when the API is reachable.
                    </div>
                  )}
                  <div className="weather-attribution">
                    Weather data by Open-Meteo
                  </div>
                </article>
              </section>
              <footer className="page-footer">
                <span>Data source: BKK Zrt., CC BY 4.0</span>
                <span>
                  All times Europe/Budapest <i>·</i> UTC storage
                </span>
              </footer>
            </>
          )}
          {page === 'Live Map' && (
            <>
              <div className="page-heading compact">
                <div>
                  <div className="eyebrow">
                    <span className="eyebrow-mark">02</span> REALTIME OPERATIONS
                  </div>
                  <h1>
                    Live map<span className="heading-period">.</span>
                  </h1>
                  <p>
                    Current vehicle positions from the latest available BKK
                    feed.
                  </p>
                </div>
                <div className="map-filters">
                  <div className="map-filter">
                    <label htmlFor="line-select">FILTER BY LINE</label>
                    <select
                      id="line-select"
                      value={selectedLine}
                      onChange={(event) => setSelectedLine(event.target.value)}
                    >
                      <option value="">All lines</option>
                      {routeRows.map((r) => (
                        <option key={r.route_id} value={r.route_id}>
                          {r.short_name || r.route_id} ·{' '}
                          {r.long_name || 'Route'}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="map-filter">
                    <label htmlFor="type-select">VEHICLE TYPE</label>
                    <select
                      id="type-select"
                      value={selectedType}
                      onChange={(event) => setSelectedType(event.target.value)}
                    >
                      <option value="">All types</option>
                      {[
                        'Bus',
                        'Tram',
                        'Metro',
                        'Trolleybus',
                        'Train',
                        'Other',
                      ].map((type) => (
                        <option key={type}>{type}</option>
                      ))}
                    </select>
                  </div>
                </div>
              </div>
              <article className="card full-map-card">
                <div className="card-header">
                  <div>
                    <div className="section-kicker">
                      BUDAPEST TRANSIT NETWORK
                    </div>
                    <h2>Vehicle positions</h2>
                  </div>
                  <span className="tiny-status">
                    <i /> {visibleVehicles.length} tracked
                  </span>
                </div>
                {vehicles.isError ? (
                  <Empty
                    title="Vehicle feed unavailable"
                    detail="The API could not return current vehicle positions. Check backend and BKK configuration."
                  />
                ) : visibleVehicles.length ? (
                  <MapView
                    vehicles={visibleVehicles}
                    routes={routeRows}
                    stops={stops.data || []}
                    full
                  />
                ) : (
                  <div className="map-empty">
                    <MapView
                      vehicles={[]}
                      routes={routeRows}
                      stops={stops.data || []}
                      full
                    />
                    <div className="map-empty-message">
                      <BusFront size={20} />
                      <b>No vehicle positions yet</b>
                      <span>
                        Positions will appear when the BKK collector has
                        ingested its first snapshot.
                      </span>
                    </div>
                  </div>
                )}
                <div className="map-legend">
                  <span>
                    <i className="legend-vehicle" /> Buses & surface vehicles
                  </span>
                  <span>
                    <i className="legend-stop" /> Stops from GTFS
                  </span>
                  <small>
                    Positions are feed observations; delay is only shown when
                    explicitly reported.
                  </small>
                </div>
              </article>
            </>
          )}
          {page === 'Analytics' && <AnalyticsPage routes={routeRows} />}
          {page === 'Heatmaps' && <HeatmapsPage routes={routeRows} />}
          {page === 'Predictions' && (
            <PredictionsPage
              model={model.data}
              routes={routeRows}
              stops={stops.data || []}
            />
          )}
          {page === 'Data Sources' && <DataSourcesPage status={status.data} />}
        </div>
      </main>
    </div>
  )
}

function LineList({
  data,
  loading,
}: {
  data: DelayByLine[]
  loading: boolean
}) {
  if (loading) return <div className="list-state">Loading delay records…</div>
  if (!data.length)
    return (
      <div className="list-empty">
        <Waves size={20} />
        <b>No delay records yet</b>
        <span>
          Lines appear after GTFS-Realtime trip updates are collected.
        </span>
      </div>
    )
  return (
    <div className="line-list">
      {[...data]
        .sort((a, b) => b.average_delay_seconds - a.average_delay_seconds)
        .slice(0, 5)
        .map((item, i) => (
          <div className="line-row" key={item.route_id}>
            <span className={`line-number line-tone-${i % 4}`}>
              {item.route_id}
            </span>
            <span className="line-name">
              <b>{item.route_id}</b>
              <small>{item.sample_count} observations</small>
            </span>
            <span className="line-delay">
              {(item.average_delay_seconds / 60).toFixed(1)} <small>min</small>
            </span>
          </div>
        ))}
    </div>
  )
}

function ChartEmpty({
  title = 'No delay observations yet',
}: {
  title?: string
}) {
  return (
    <Empty
      title={title}
      detail="This chart will populate from collected BKK delay observations. Nothing is simulated."
    />
  )
}

function StopDelayMap({
  stops,
  data,
}: {
  stops: TransitStop[]
  data: DelayByLine[]
}) {
  const delays = new Map(data.map((item) => [item.stop_id, item]))
  return (
    <div className="stop-delay-map">
      <MapContainer
        center={[47.4979, 19.0402]}
        zoom={11}
        zoomControl={false}
        scrollWheelZoom
        className="map"
      >
        <TileLayer
          attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
          url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
        />
        {stops.map((stop) => {
          const row = delays.get(stop.stop_id)
          if (!row || stop.latitude === null || stop.longitude === null)
            return null
          const color =
            row.value_seconds > 60
              ? '#e4a95e'
              : row.value_seconds < -60
                ? '#91a8d7'
                : '#79cbb5'
          return (
            <CircleMarker
              key={stop.stop_id}
              center={[stop.latitude, stop.longitude]}
              radius={Math.min(
                10,
                4 + Math.log2(Math.max(1, row.sample_count)),
              )}
              pathOptions={{
                color: '#111720',
                weight: 1,
                fillColor: color,
                fillOpacity: 0.85,
              }}
            >
              <Popup>
                <div className="map-popup">
                  <b>{stop.name || stop.stop_id}</b>
                  <span>
                    {Math.round(row.value_seconds)}s {row.aggregation} delay
                  </span>
                  <span>{row.sample_count} observations</span>
                </div>
              </Popup>
            </CircleMarker>
          )
        })}
      </MapContainer>
    </div>
  )
}

function useFilterParams(
  range: string,
  routeId: string,
  aggregation: string,
  vehicleType: string,
  weekday: string,
) {
  const today = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Europe/Budapest',
  }).format(new Date())
  const params = new URLSearchParams({ aggregation })
  if (routeId) params.set('route_id', routeId)
  if (vehicleType) params.set('vehicle_type', vehicleType)
  if (weekday) params.set('weekday', weekday)
  if (range !== 'all') {
    const start = new Date(`${today}T00:00:00Z`)
    start.setUTCDate(start.getUTCDate() - Number(range) + 1)
    params.set('start_date', start.toISOString().slice(0, 10))
    params.set('end_date', today)
  }
  return params.toString()
}

function FilterBar({
  routes,
  range,
  setRange,
  routeId,
  setRouteId,
  aggregation,
  setAggregation,
  vehicleType,
  setVehicleType,
  weekday,
  setWeekday,
}: {
  routes: Route[]
  range: string
  setRange: (value: string) => void
  routeId: string
  setRouteId: (value: string) => void
  aggregation: string
  setAggregation: (value: string) => void
  vehicleType: string
  setVehicleType: (value: string) => void
  weekday: string
  setWeekday: (value: string) => void
}) {
  return (
    <div className="filter-bar">
      <label>
        <span>DATE RANGE</span>
        <select
          value={range}
          onChange={(event) => setRange(event.target.value)}
        >
          <option value="7">Last 7 days</option>
          <option value="30">Last 30 days</option>
          <option value="90">Last 90 days</option>
          <option value="all">All data</option>
        </select>
      </label>
      <label>
        <span>SEARCH LINE</span>
        <input
          list="route-options"
          value={routeId}
          onChange={(event) => setRouteId(event.target.value)}
          placeholder="All lines"
        />
        <datalist id="route-options">
          {routes.map((route) => (
            <option
              key={route.route_id}
              value={route.route_id}
              label={route.short_name || route.route_id}
            >
              {route.long_name || route.route_id}
            </option>
          ))}
        </datalist>
      </label>
      <label>
        <span>VEHICLE TYPE</span>
        <select
          value={vehicleType}
          onChange={(event) => setVehicleType(event.target.value)}
        >
          <option value="">All types</option>
          <option value="3">Bus</option>
          <option value="0">Tram</option>
          <option value="1">Metro</option>
          <option value="11">Trolleybus</option>
          <option value="2">Rail</option>
        </select>
      </label>
      <label>
        <span>DAY OF WEEK</span>
        <select
          value={weekday}
          onChange={(event) => setWeekday(event.target.value)}
        >
          <option value="">Every day</option>
          {[
            'Monday',
            'Tuesday',
            'Wednesday',
            'Thursday',
            'Friday',
            'Saturday',
            'Sunday',
          ].map((day, index) => (
            <option value={String(index)} key={day}>
              {day}
            </option>
          ))}
        </select>
      </label>
      <label>
        <span>AGGREGATE</span>
        <select
          value={aggregation}
          onChange={(event) => setAggregation(event.target.value)}
        >
          <option value="average">Average</option>
          <option value="median">Median</option>
        </select>
      </label>
    </div>
  )
}

function AnalyticsPage({ routes }: { routes: Route[] }) {
  const [range, setRange] = useState('30')
  const [routeId, setRouteId] = useState('')
  const [aggregation, setAggregation] = useState('average')
  const [vehicleType, setVehicleType] = useState('')
  const [weekday, setWeekday] = useState('')
  const [selectedRoute, setSelectedRoute] = useState('')
  const params = useFilterParams(
    range,
    routeId,
    aggregation,
    vehicleType,
    weekday,
  )
  const query = useData<DelayByLine[]>(`analytics-${params}`, () =>
    api.byLine(params),
  )
  const dateQuery = useData<DelayByLine[]>(`analytics-date-${params}`, () =>
    api.byDate(params),
  )
  const observationParams = new URLSearchParams({
    route_id: selectedRoute,
    limit: '100',
  })
  const dateParams = new URLSearchParams(params)
  dateParams.forEach((value, key) => {
    if (key !== 'aggregation') observationParams.set(key, value)
  })
  const observations = useQuery({
    queryKey: ['observations', observationParams.toString()],
    queryFn: () => api.observations(observationParams.toString()),
    enabled: Boolean(selectedRoute),
  })
  const data = query.data || []
  const loading = query.isLoading
  const sorted = [...data].sort((a, b) => b.value_seconds - a.value_seconds)
  return (
    <>
      <div className="page-heading compact">
        <div>
          <div className="eyebrow">
            <span className="eyebrow-mark">03</span> HISTORICAL PERFORMANCE
          </div>
          <h1>
            Delay analytics<span className="heading-period">.</span>
          </h1>
          <p>Explore observed service delays across the network.</p>
        </div>
      </div>
      <FilterBar
        routes={routes}
        range={range}
        setRange={setRange}
        routeId={routeId}
        setRouteId={setRouteId}
        aggregation={aggregation}
        setAggregation={setAggregation}
        vehicleType={vehicleType}
        setVehicleType={setVehicleType}
        weekday={weekday}
        setWeekday={setWeekday}
      />
      <div className="metrics-grid analytics-metrics">
        <Metric
          label="Observed lines"
          value={data.length ? String(data.length) : '—'}
          icon={TramFront}
          tone="mint"
        />
        <Metric
          label="Delay records"
          value={
            data.length
              ? data
                  .reduce((n, x) => n + x.sample_count, 0)
                  .toLocaleString('en-GB')
              : '—'
          }
          icon={Database}
          tone="blue"
        />
        <Metric
          label="Highest line delay"
          value={
            sorted.length
              ? `${(sorted[0].value_seconds / 60).toFixed(1)} min`
              : '—'
          }
          icon={TrendingUp}
          tone="gold"
        />
        <Metric
          label="Median delay"
          value={
            sorted.length
              ? `${(sorted[0].median_delay_seconds / 60).toFixed(1)} min`
              : '—'
          }
          icon={Activity}
          tone="rose"
        />
      </div>
      <div className="analytics-columns">
        <article className="card chart-card">
          <div className="card-header">
            <div>
              <div className="section-kicker">
                {aggregation.toUpperCase()} DELAY BY ROUTE
              </div>
              <h2>Service comparison</h2>
            </div>
            <span className="chart-unit">
              Minutes · select a bar to inspect
            </span>
          </div>
          {loading ? (
            <div className="list-state">Loading analytics…</div>
          ) : sorted.length ? (
            <ResponsiveContainer width="100%" height={280}>
              <BarChart
                data={sorted.slice(0, 12).map((d) => ({
                  line: d.route_id,
                  delay: +(d.value_seconds / 60).toFixed(2),
                  samples: d.sample_count,
                }))}
                onClick={(event) => {
                  if (event?.activeLabel)
                    setSelectedRoute(String(event.activeLabel))
                }}
                margin={{ top: 10, right: 5, left: -22, bottom: 0 }}
              >
                <CartesianGrid stroke="#272d38" vertical={false} />
                <XAxis
                  dataKey="line"
                  tick={{ fill: '#929bad', fontSize: 11 }}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis
                  tick={{ fill: '#737d90', fontSize: 11 }}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip
                  contentStyle={{
                    background: '#171b24',
                    border: '1px solid #303744',
                    borderRadius: 8,
                    color: '#f3f4f6',
                  }}
                  formatter={(value, _name, item) => [
                    `${value} min`,
                    `${aggregation} · n=${item.payload.samples}`,
                  ]}
                />
                <Bar dataKey="delay" cursor="pointer" radius={[4, 4, 0, 0]}>
                  {sorted.slice(0, 12).map((d, i) => (
                    <Cell
                      key={d.route_id}
                      fill={
                        d.route_id === selectedRoute ? '#e5b76b' : '#79e3d3'
                      }
                      opacity={i === 0 ? 1 : 0.72}
                    />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          ) : (
            <ChartEmpty />
          )}
        </article>
        <article className="card insight-card">
          <div className="section-kicker">HOW TO READ THIS</div>
          <h2>Observed, not inferred.</h2>
          <p>
            Delay summaries use explicit GTFS-Realtime delay fields. Where
            available, a reported event time can be compared with the static
            GTFS schedule.
          </p>
          <div className="insight-rule" />
          <div className="legend-row">
            <span className="legend-swatch mint-swatch" /> On time{' '}
            <small>−60s to +60s</small>
          </div>
          <div className="legend-row">
            <span className="legend-swatch gold-swatch" /> Delayed{' '}
            <small>over +60s</small>
          </div>
          <div className="legend-row">
            <span className="legend-swatch blue-swatch" /> Early{' '}
            <small>under −60s</small>
          </div>
          <div className="sample-note">
            <CircleHelp size={15} /> Each line includes a visible observation
            count.
          </div>
        </article>
      </div>
      <article className="card chart-card time-series-card">
        <div className="card-header">
          <div>
            <div className="section-kicker">
              DAILY TREND · BUDAPEST LOCAL TIME
            </div>
            <h2>Delay over time</h2>
          </div>
          <span className="chart-unit">{aggregation} · minutes</span>
        </div>
        {dateQuery.isLoading ? (
          <div className="list-state">Loading daily trend…</div>
        ) : dateQuery.data?.length ? (
          <ResponsiveContainer width="100%" height={260}>
            <LineChart
              data={dateQuery.data.map((row) => ({
                ...row,
                delay: +(row.value_seconds / 60).toFixed(2),
              }))}
              margin={{ top: 10, right: 12, left: -18, bottom: 0 }}
            >
              <CartesianGrid stroke="#272d38" vertical={false} />
              <XAxis
                dataKey="date"
                tick={{ fill: '#929bad', fontSize: 11 }}
                axisLine={false}
                tickLine={false}
              />
              <YAxis
                tick={{ fill: '#737d90', fontSize: 11 }}
                axisLine={false}
                tickLine={false}
              />
              <Tooltip
                contentStyle={{
                  background: '#171b24',
                  border: '1px solid #303744',
                  borderRadius: 8,
                  color: '#f3f4f6',
                }}
                formatter={(value, _name, item) => [
                  `${value} min`,
                  `${aggregation} · n=${item.payload.sample_count}`,
                ]}
              />
              <Line
                type="monotone"
                dataKey="delay"
                stroke="#79e3d3"
                strokeWidth={2}
                dot={false}
                activeDot={{ r: 4 }}
              />
            </LineChart>
          </ResponsiveContainer>
        ) : (
          <ChartEmpty title="No daily observations" />
        )}
      </article>
      {selectedRoute && (
        <article className="card observations-card">
          <div className="card-header">
            <div>
              <div className="section-kicker">UNDERLYING RECORDS</div>
              <h2>Line {selectedRoute} · recent observations</h2>
            </div>
            <button
              className="text-button"
              onClick={() => setSelectedRoute('')}
            >
              Close <X size={14} />
            </button>
          </div>
          {observations.isLoading ? (
            <div className="list-state">Loading observations…</div>
          ) : observations.data?.length ? (
            <div className="observation-table">
              <div>
                <b>Observed</b>
                <b>Stop</b>
                <b>Trip</b>
                <b>Delay</b>
              </div>
              {observations.data.map((row, index) => (
                <div
                  key={`${row.trip_id}-${row.stop_id}-${row.observed_at}-${index}`}
                >
                  <span>
                    {new Date(row.observed_at).toLocaleString('en-GB')}
                  </span>
                  <span>{row.stop_id || '—'}</span>
                  <span>{row.trip_id || '—'}</span>
                  <span>
                    {row.delay_seconds == null
                      ? 'Unavailable'
                      : `${(row.delay_seconds / 60).toFixed(1)} min`}
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <ChartEmpty title="No records for this line" />
          )}
        </article>
      )}
    </>
  )
}

function HeatmapsPage({ routes }: { routes: Route[] }) {
  const [range, setRange] = useState('all')
  const [routeId, setRouteId] = useState('')
  const [aggregation, setAggregation] = useState('average')
  const [vehicleType, setVehicleType] = useState('')
  const [weekday, setWeekday] = useState('')
  const params = useFilterParams(
    range,
    routeId,
    aggregation,
    vehicleType,
    weekday,
  )
  const lineQuery = useData<DelayByLine[]>(`heat-line-${params}`, () =>
    api.byLine(params),
  )
  const stopsQuery = useData<TransitStop[]>('heatmap-stops', api.stops, 300_000)
  const stopQuery = useData<DelayByLine[]>(`heat-stop-${params}`, () =>
    api.byStop(params),
  )
  const hourQuery = useData<DelayByLine[]>(`heat-hour-${params}`, () =>
    api.byHour(params),
  )
  const data = lineQuery.data || []
  const stopData = stopQuery.data || []
  const hourData = hourQuery.data || []
  const loading = lineQuery.isLoading
  const sorted = [...data].sort((a, b) => b.value_seconds - a.value_seconds)
  return (
    <>
      <div className="page-heading compact">
        <div>
          <div className="eyebrow">
            <span className="eyebrow-mark">04</span> SPATIAL & TEMPORAL PATTERNS
          </div>
          <h1>
            Delay heatmaps<span className="heading-period">.</span>
          </h1>
          <p>Find where service delays cluster, with sample sizes alongside.</p>
        </div>
      </div>
      <FilterBar
        routes={routes}
        range={range}
        setRange={setRange}
        routeId={routeId}
        setRouteId={setRouteId}
        aggregation={aggregation}
        setAggregation={setAggregation}
        vehicleType={vehicleType}
        setVehicleType={setVehicleType}
        weekday={weekday}
        setWeekday={setWeekday}
      />
      <div className="heatmap-grid">
        <article className="card heatmap-card">
          <div className="card-header">
            <div>
              <div className="section-kicker">ROUTE AGGREGATION</div>
              <h2>Delay by line</h2>
            </div>
            <span className="aggregation">{aggregation} · seconds</span>
          </div>
          {loading ? (
            <div className="list-state">Loading…</div>
          ) : sorted.length ? (
            <div className="heat-rows">
              {sorted.slice(0, 14).map((row) => (
                <div className="heat-row" key={row.route_id}>
                  <span>{row.route_id}</span>
                  <div className="heat-track">
                    <div
                      className="heat-fill"
                      style={{
                        width: `${Math.min(100, Math.max(5, (Math.abs(row.value_seconds) / Math.max(1, Math.abs(sorted[0].value_seconds))) * 100))}%`,
                      }}
                    />
                  </div>
                  <b>{Math.round(row.value_seconds)}s</b>
                  <small>n={row.sample_count}</small>
                </div>
              ))}
            </div>
          ) : (
            <ChartEmpty />
          )}
        </article>
        <article className="card heatmap-card">
          <div className="card-header">
            <div>
              <div className="section-kicker">STOP AGGREGATION</div>
              <h2>Delay by stop</h2>
            </div>
            <span className="aggregation">{aggregation} · seconds</span>
          </div>
          {stopQuery.isLoading || stopsQuery.isLoading ? (
            <div className="list-state">Loading…</div>
          ) : stopData.length ? (
            <>
              <StopDelayMap stops={stopsQuery.data || []} data={stopData} />
              <div className="stop-map-legend">
                <span>
                  <i className="legend-swatch gold-swatch" /> Delayed
                </span>
                <span>
                  <i className="legend-swatch mint-swatch" /> On time
                </span>
                <span>
                  <i className="legend-swatch blue-swatch" /> Early
                </span>
                <small>Marker size reflects sample count</small>
              </div>
              <div className="heat-rows compact-heat-rows">
                {stopData.slice(0, 6).map((row) => (
                  <div className="heat-row" key={row.stop_id}>
                    <span>{row.stop_id}</span>
                    <div className="heat-track">
                      <div
                        className="heat-fill"
                        style={{
                          width: `${Math.min(100, Math.max(5, (Math.abs(row.value_seconds) / Math.max(1, Math.abs(stopData[0].value_seconds))) * 100))}%`,
                        }}
                      />
                    </div>
                    <b>{Math.round(row.value_seconds)}s</b>
                    <small
                      className={row.sample_count < 10 ? 'sample-low' : ''}
                    >
                      n={row.sample_count}
                    </small>
                  </div>
                ))}
              </div>
            </>
          ) : (
            <div className="stop-heat-empty">
              <MapIcon size={22} />
              <b>Waiting for stop-level observations</b>
              <p>
                Trip updates must include stop identifiers and delay values
                before geographic stop patterns can be calculated.
              </p>
            </div>
          )}
        </article>
        <article className="card heatmap-card hour-card">
          <div className="card-header">
            <div>
              <div className="section-kicker">TIME OF DAY · BUDAPEST LOCAL</div>
              <h2>Delay by hour</h2>
            </div>
            <span className="aggregation">24-hour view</span>
          </div>
          <div className="hours-empty">
            <div className="hour-bars">
              {Array.from({ length: 24 }, (_, i) => {
                const hour = hourData.find((row) => row.hour === i)
                const maximum = Math.max(
                  1,
                  ...hourData.map((row) => Math.abs(row.value_seconds)),
                )
                const height = hour
                  ? Math.max(5, (Math.abs(hour.value_seconds) / maximum) * 48)
                  : 3
                return (
                  <div
                    key={i}
                    className="hour-col"
                    title={
                      hour
                        ? `${hour.value_seconds.toFixed(0)}s · n=${hour.sample_count}`
                        : 'No observations'
                    }
                  >
                    <span
                      className="hour-bar"
                      style={{ height: `${height}px` }}
                    />
                    <small>
                      {i % 3 === 0 ? `${String(i).padStart(2, '0')}` : ''}
                    </small>
                  </div>
                )
              })}
            </div>
            <p>
              {hourQuery.isLoading
                ? 'Loading hourly data…'
                : hourData.length
                  ? 'Average or median delay by local hour; hover for sample counts.'
                  : 'No hourly delay data is available yet.'}
            </p>
          </div>
        </article>
      </div>
    </>
  )
}

function PredictionsPage({
  model,
  routes,
  stops,
}: {
  model?: {
    available: boolean
    reason: string
    observations_required: number
    collected_observations: number
    version?: string
    excluded_vehicle_types?: number[]
    metrics?: Record<string, unknown>
  }
  routes: Route[]
  stops: TransitStop[]
}) {
  // Vehicle types without usable delay data (metro, ferry) are not offered.
  const predictableRoutes = routes.filter(
    (route) =>
      route.route_type === null ||
      !(model?.excluded_vehicle_types ?? []).includes(route.route_type),
  )
  const [routeId, setRouteId] = useState('')
  const [stopId, setStopId] = useState('')
  const [at, setAt] = useState(() =>
    new Date(Date.now() + 60 * 60 * 1000).toISOString().slice(0, 16),
  )
  const [requested, setRequested] = useState(false)
  const prediction = useQuery({
    queryKey: ['prediction', routeId, stopId, at],
    queryFn: () => api.prediction(routeId, stopId, new Date(at).toISOString()),
    enabled: requested && Boolean(routeId) && Boolean(model?.available),
    retry: false,
  })
  const samples = model?.collected_observations ?? 0
  const required = model?.observations_required ?? 500
  const progress = Math.min(100, (samples / required) * 100)
  return (
    <>
      <div className="page-heading compact">
        <div>
          <div className="eyebrow">
            <span className="eyebrow-mark">05</span> MACHINE LEARNING
          </div>
          <h1>
            Delay predictions<span className="heading-period">.</span>
          </h1>
          <p>
            Forecast estimates are kept distinct from observed service data.
          </p>
        </div>
        <span className="model-badge">
          <i /> {model?.available ? 'MODEL EVALUATED' : 'MODEL NOT READY'}
        </span>
      </div>
      <article className="card prediction-card">
        <div className="prediction-orbit">
          <div className="orbit orbit-one" />
          <div className="orbit orbit-two" />
          <div className="orbit-center">
            <Activity size={27} />
          </div>
          <span className="orbit-point point-a" />
          <span className="orbit-point point-b" />
          <span className="orbit-point point-c" />
        </div>
        <div className="prediction-copy">
          <div className="section-kicker">TRAINING STATUS</div>
          <h2>
            {model?.available ? 'Model ready' : 'Collecting the foundation.'}
          </h2>
          <p>
            {model?.reason ||
              'Predictions become available after a chronological validation confirms the model performs better than the historical average delay of each line.'}
          </p>
          <div className="progress-track">
            <span style={{ width: `${progress}%` }} />
          </div>
          <div className="progress-label">
            <span>Delay observations collected</span>
            <b>
              {samples.toLocaleString('en-GB')} / {required}
            </b>
          </div>
          <div className="prediction-tags">
            <span>
              <CalendarDays size={13} /> Time features
            </span>
            <span>
              <CloudSun size={13} /> Weather history
            </span>
            <span>
              <TrainFront size={13} /> Route context
            </span>
          </div>
        </div>
      </article>
      <article className="card prediction-form">
        <div>
          <div className="section-kicker">ESTIMATE A TRIP</div>
          <h2>Prediction input</h2>
          <p>
            Choose a route, optional stop, and time in your browser’s local
            timezone.
          </p>
        </div>
        <div className="prediction-fields">
          <label>
            Route
            <select
              value={routeId}
              onChange={(event) => {
                setRouteId(event.target.value)
                setRequested(false)
              }}
            >
              <option value="">Select a line</option>
              {predictableRoutes.map((route) => (
                <option key={route.route_id} value={route.route_id}>
                  {route.short_name || route.route_id} ·{' '}
                  {route.long_name || 'Route'}
                </option>
              ))}
            </select>
          </label>
          <label>
            Stop (optional)
            <input
              list="prediction-stops"
              value={stopId}
              onChange={(event) => setStopId(event.target.value)}
              placeholder="Any stop"
            />
            <datalist id="prediction-stops">
              {stops.map((stop) => (
                <option
                  key={stop.stop_id}
                  value={stop.stop_id}
                  label={stop.name || stop.stop_id}
                />
              ))}
            </datalist>
          </label>
          <label>
            Time
            <input
              type="datetime-local"
              value={at}
              onChange={(event) => setAt(event.target.value)}
            />
          </label>
          <button
            disabled={!model?.available || !routeId || prediction.isFetching}
            onClick={() => setRequested(true)}
          >
            {prediction.isFetching ? 'Estimating…' : 'Estimate delay'}{' '}
            <ArrowUpRight size={14} />
          </button>
        </div>
        {prediction.data && (
          <div className="prediction-result">
            <div>
              <span>MODEL ESTIMATE</span>
              <b>
                {(prediction.data.predicted_delay_seconds / 60).toFixed(1)} min
              </b>
            </div>
            <div>
              <span>WEATHER CONTEXT</span>
              <b>
                {prediction.data.weather?.temperature_c == null
                  ? 'Unavailable'
                  : `${prediction.data.weather.temperature_c} °C`}
              </b>
            </div>
            <div>
              <span>MODEL VERSION</span>
              <b>{prediction.data.model_version}</b>
            </div>
            <div>
              <span>ISSUED</span>
              <b>
                {new Date(prediction.data.issued_at).toLocaleString('en-GB')}
              </b>
            </div>
          </div>
        )}
        {prediction.isError && (
          <p className="prediction-error">
            {(prediction.error as Error).message}. Check model status and
            weather availability.
          </p>
        )}
      </article>
      <div className="prediction-footnote">
        <AlertTriangle size={15} />
        <span>
          Predictions will only be shown after a chronological holdout
          evaluation. No estimated delay is presented as a confirmed realtime
          measurement. Metro and ferry lines are not offered: BKK reports a
          constant 0 delay for them, so there is nothing to predict.
        </span>
      </div>
    </>
  )
}

function DataSourcesPage({ status }: { status?: SystemStatus }) {
  return (
    <>
      <div className="page-heading compact">
        <div>
          <div className="eyebrow">
            <span className="eyebrow-mark">06</span> DATA & SYSTEM HEALTH
          </div>
          <h1>
            Data sources<span className="heading-period">.</span>
          </h1>
          <p>Provider connections, collection freshness and attribution.</p>
        </div>
        <span className="data-count">2 providers</span>
      </div>
      <div className="source-grid">
        <article className="card source-card">
          <div className="source-head">
            <div className="provider-icon bkk-icon">
              <Waves size={20} />
            </div>
            <div>
              <span className="section-kicker">TRANSIT NETWORK</span>
              <h2>BKK OpenData</h2>
            </div>
            <span
              className={`source-state ${status?.bkk_configured ? 'source-on' : ''}`}
            >
              <i />
              {status?.bkk_configured ? 'Configured' : 'Not configured'}
            </span>
          </div>
          <p>
            Official GTFS static schedules and GTFS-Realtime vehicle positions
            and trip updates.
          </p>
          <div className="source-details">
            <div>
              <span>Vehicle positions</span>
              <b>
                {status?.realtime_last_observation
                  ? new Date(status.realtime_last_observation).toLocaleString(
                      'en-GB',
                    )
                  : 'No observations'}
              </b>
            </div>
            <div>
              <span>Trip update history</span>
              <b>Collected locally</b>
            </div>
          </div>
          <div className="ingestion-runs">
            <div className="section-kicker">RECENT COLLECTION RUNS</div>
            {status?.recent_ingestion_runs?.length ? (
              status.recent_ingestion_runs.map((run, index) => (
                <div className="ingestion-run" key={`${run.source}-${index}`}>
                  <b>{run.source.replace('.pb', '')}</b>
                  <span
                    className={
                      run.status === 'success' ? 'run-ok' : 'run-failed'
                    }
                  >
                    {run.status}
                  </span>
                  <small>
                    {run.records_count} records ·{' '}
                    {new Date(run.started_at).toLocaleTimeString('en-GB')}
                  </small>
                </div>
              ))
            ) : (
              <small className="no-runs">No collector runs recorded.</small>
            )}
          </div>
          <div className="source-actions">
            <code>BKK_API_KEY=••••••••</code>
            <a href="https://opendata.bkk.hu/" target="_blank" rel="noreferrer">
              Open BKK OpenData <ArrowUpRight size={13} />
            </a>
          </div>
          <div className="attribution">Data source: BKK Zrt., CC BY 4.0</div>
        </article>
        <article className="card source-card">
          <div className="source-head">
            <div className="provider-icon weather-provider">
              <CloudSun size={20} />
            </div>
            <div>
              <span className="section-kicker">WEATHER CONDITIONS</span>
              <h2>Open-Meteo</h2>
            </div>
            <span className="source-state source-on">
              <i />
              {weatherOnlineLabel()}
            </span>
          </div>
          <p>
            Hourly Budapest weather conditions joined by timestamp for delay
            analysis and future model features.
          </p>
          <div className="weather-variable-list">
            <span>Temperature</span>
            <span>Precipitation</span>
            <span>Wind & gusts</span>
            <span>Humidity</span>
            <span>Snowfall</span>
            <span>Weather code</span>
          </div>
          <div className="source-actions">
            <code>47.4979° N · 19.0402° E</code>
            <a
              href="https://open-meteo.com/en/docs"
              target="_blank"
              rel="noreferrer"
            >
              Open API docs <ArrowUpRight size={13} />
            </a>
          </div>
          <div className="attribution">Weather data provided by Open-Meteo</div>
        </article>
      </div>
      <article className="card collection-note">
        <div className="collection-icon">
          <Database size={18} />
        </div>
        <div>
          <div className="section-kicker">HISTORY & FRESHNESS</div>
          <h2>Historical data starts with collection.</h2>
          <p>
            {status?.historical_note ||
              'Current feeds do not include historical snapshots. The local collector builds a history from the moment it is enabled.'}{' '}
            Retention is configurable and timestamps are stored in UTC.
          </p>
        </div>
        <div className="collector-state">
          <span className="status-dot" />
          <b>
            {status?.realtime_available ? 'Receiving data' : 'Collector idle'}
          </b>
        </div>
      </article>
    </>
  )
}

function weatherOnlineLabel() {
  return 'Available via API'
}

export default App
