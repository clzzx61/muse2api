import http from './request'

// ── 账号池 ──
export const getPool = () => http.get('/api/pool')
export const renewAccount = (email) => http.post('/api/pool/renew', { email })
export const renewAll = () => http.post('/api/pool/renew_all')
export const setPoolState = (email, state) => http.post('/api/pool/state', { email, state })
export const getPoolSettings = () => http.get('/api/pool/settings')
export const savePoolSettings = (payload) => http.post('/api/pool/settings', payload)

// ── 定时续期 ──
export const getKeepalive = () => http.get('/api/pool/keepalive')
export const startKeepalive = () => http.post('/api/pool/keepalive/start')
export const stopKeepalive = () => http.post('/api/pool/keepalive/stop')
export const runKeepaliveNow = () => http.post('/api/pool/keepalive/run')

// ── API 密钥 ──
export const listKeys = () => http.get('/api/keys')
export const createKey = (name) => http.post('/api/keys', { name })
export const revokeKey = (id) => http.delete(`/api/keys/${id}`)

// ── 任务 ──
export const listJobs = (params) => http.get('/api/jobs', { params })
export const getJob = (id) => http.get(`/api/jobs/${id}`)
export const cancelJob = (id) => http.post(`/api/jobs/${id}/cancel`)

// ── 媒体库 ──
export const listMedia = (params) => http.get('/api/media', { params })
export const deleteMedia = (filename) => http.delete(`/api/media/${encodeURIComponent(filename)}`)
export const mediaContentUrl = (filename) =>
  `${import.meta.env.VITE_API_BASE || ''}/api/media/${encodeURIComponent(filename)}/content`

// ── 服务状态 ──
export const getServiceStatus = () => http.get('/api/service/status')
