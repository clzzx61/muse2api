<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  getPool, renewAccount, renewAll, setPoolState,
  getPoolSettings, savePoolSettings, getKeepalive, startKeepalive, stopKeepalive, runKeepaliveNow,
  getServiceStatus,
} from '@/api/museapi'
import { fmtTime } from '@/api/request'

const loading = ref(false)
const busy = ref('')
const items = ref([])
const stats = ref({})
const keepalive = ref({})
const settings = ref({ account_concurrency: 2, keepalive_interval_s: 21600, api_workers: 2 })
const showSettings = ref(false)
let timer = null

const STATE = {
  idle: { text: '可用', type: 'success' },
  cooldown: { text: '冷却中', type: 'warning' },
  invalid: { text: '会话失效', type: 'danger' },
  disabled: { text: '已停用', type: 'info' },
  empty: { text: '无会话', type: 'info' },
}
const stateOf = (s) => STATE[s] || { text: s || '-', type: 'info' }

async function load() {
  loading.value = true
  try {
    const data = await getPool()
    items.value = data.items || []
    stats.value = data.stats || {}
    keepalive.value = await getKeepalive()
  } catch (e) {
    ElMessage.error('加载账号池失败: ' + e.message)
  } finally {
    loading.value = false
  }
}

async function withBusy(key, fn, okText) {
  busy.value = key
  try {
    await fn()
    if (okText) ElMessage.success(okText)
    await load()
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    busy.value = ''
  }
}

const renewing = (email) => busy.value === 'renew:' + email
function renew(email) {
  withBusy('renew:' + email, async () => {
    const res = await renewAccount(email)
    const r = res.result || {}
    if (r.ok) ElMessage.success(`${email} 续期成功${r.rotated?.length ? '，已更新 ' + r.rotated.join(', ') : ''}`)
    else ElMessage.warning(`${email}：${r.message || r.error_class || '续期未成功'}`)
  })
}

function renewAllAccounts() {
  withBusy('renewAll', async () => {
    const res = await renewAll()
    ElMessage.success(`已续期 ${res.ok_count}/${res.total} 个账号`)
  }, '')
}

async function toggle(row) {
  const next = row.pool_state === 'disabled' ? 'idle' : 'disabled'
  if (next === 'disabled') {
    await ElMessageBox.confirm(`停用后 ${row.email} 不再被使用，也不会自动续期。`, '停用账号', { type: 'warning' })
  }
  await withBusy('state:' + row.email, () => setPoolState(row.email, next), next === 'disabled' ? '已停用' : '已恢复可用')
}

async function openSettings() {
  try {
    const [pool, service] = await Promise.all([getPoolSettings(), getServiceStatus()])
    settings.value = { ...pool, api_workers: service?.jobs?.workers ?? 2 }
    showSettings.value = true
  } catch (e) {
    ElMessage.error(e.message)
  }
}

async function saveSettings() {
  await withBusy('settings', () => savePoolSettings(settings.value), '设置已保存')
  showSettings.value = false
}

const cards = computed(() => [
  { label: '账号总数', value: stats.value.total ?? 0 },
  { label: '可用', value: stats.value.idle ?? 0, type: 'success' },
  { label: '冷却中', value: stats.value.cooldown ?? 0, type: 'warning' },
  { label: '会话失效', value: stats.value.invalid ?? 0, type: 'danger' },
  { label: '已停用', value: stats.value.disabled ?? 0, type: 'info' },
  { label: '执行中任务', value: stats.value.in_flight ?? 0, type: 'primary' },
])

const intervalHours = computed(() => {
  const s = keepalive.value.keepalive_interval_s || stats.value.keepalive_interval_s
  return s ? (s / 3600).toFixed(1) : '-'
})

onMounted(() => {
  load()
  timer = setInterval(load, 15000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <div class="page">
    <el-row :gutter="12">
      <el-col v-for="c in cards" :key="c.label" :xs="12" :sm="8" :md="4">
        <el-card shadow="never" class="stat-card">
          <div class="stat-label">{{ c.label }}</div>
          <div class="stat-value" :class="c.type">{{ c.value }}</div>
        </el-card>
      </el-col>
    </el-row>

    <el-card shadow="never" class="block">
      <el-descriptions :column="3" size="small" border>
        <el-descriptions-item label="定时续期">
          <el-tag :type="keepalive.running ? 'success' : 'info'" size="small">{{ keepalive.running ? '运行中' : '未运行' }}</el-tag>
          <span class="muted"> 每 {{ intervalHours }} 小时</span>
        </el-descriptions-item>
        <el-descriptions-item label="上次检查">{{ fmtTime(keepalive.last_run) }}</el-descriptions-item>
        <el-descriptions-item label="单账号并发上限">{{ stats.value.account_concurrency ?? '-' }}</el-descriptions-item>
      </el-descriptions>
      <div class="toolbar">
        <el-button size="small" type="primary" :loading="busy === 'renewAll'" @click="renewAllAccounts">全部续期</el-button>
        <el-button size="small" :loading="busy === 'kaRun'" @click="withBusy('kaRun', runKeepaliveNow, '已检查到期账号')">立即检查续期</el-button>
        <el-button v-if="!keepalive.running" size="small" @click="withBusy('kaStart', startKeepalive, '定时续期已启动')">启动定时续期</el-button>
        <el-button v-else size="small" @click="withBusy('kaStop', stopKeepalive, '定时续期已停止')">停止定时续期</el-button>
        <el-button size="small" @click="openSettings">设置</el-button>
        <el-button size="small" @click="load">刷新</el-button>
      </div>
    </el-card>

    <el-card shadow="never" class="block">
      <el-table :data="items" v-loading="loading" size="small" stripe>
        <el-table-column prop="email" label="邮箱" min-width="220" show-overflow-tooltip />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="stateOf(row.pool_state).type" size="small">{{ stateOf(row.pool_state).text }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="proxy" label="代理" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ row.proxy || '未记录' }}</template>
        </el-table-column>
        <el-table-column label="云端机器" width="110">
          <template #default="{ row }">{{ row.vm_state || '-' }}</template>
        </el-table-column>
        <el-table-column label="会话过期" width="160">
          <template #default="{ row }">{{ fmtTime(row.session_expires_at) }}</template>
        </el-table-column>
        <el-table-column label="最近续期" width="160">
          <template #default="{ row }">{{ fmtTime(row.last_renewed_at) }}</template>
        </el-table-column>
        <el-table-column prop="fail_count" label="失败次数" width="90" />
        <el-table-column prop="in_flight" label="执行中" width="80" />
        <el-table-column prop="pool_note" label="备注" min-width="200" show-overflow-tooltip />
        <el-table-column label="操作" width="170" fixed="right">
          <template #default="{ row }">
            <el-button
              size="small" :loading="renewing(row.email)" :disabled="row.pool_state === 'empty'"
              @click="renew(row.email)"
            >续期</el-button>
            <el-button size="small" :type="row.pool_state === 'disabled' ? 'success' : 'warning'" plain @click="toggle(row)">
              {{ row.pool_state === 'disabled' ? '启用' : '停用' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="showSettings" title="账号池设置" width="460px">
      <el-form label-width="150px">
        <el-form-item label="单账号并发上限">
          <el-input-number v-model="settings.account_concurrency" :min="1" :max="20" />
        </el-form-item>
        <el-form-item label="续期间隔（秒）">
          <el-input-number v-model="settings.keepalive_interval_s" :min="60" :step="600" />
        </el-form-item>
        <el-form-item label="后台任务线程数">
          <el-input-number v-model="settings.api_workers" :min="1" :max="16" />
          <div class="hint form-hint">修改后重启服务生效</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showSettings = false">取消</el-button>
        <el-button type="primary" :loading="busy === 'settings'" @click="saveSettings">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.page { display: flex; flex-direction: column; gap: 16px; }
.block { margin-bottom: 0; }
.stat-card { margin-bottom: 16px; cursor: default; }
.stat-label { font-size: 12px; color: var(--el-text-color-secondary); }
.stat-value { font-size: 24px; font-weight: 600; margin-top: 4px; }
.stat-value.success { color: var(--el-color-success); }
.stat-value.warning { color: var(--el-color-warning); }
.stat-value.danger { color: var(--el-color-danger); }
.stat-value.info { color: var(--el-text-color-secondary); }
.toolbar { margin-top: 12px; display: flex; flex-wrap: wrap; gap: 8px; }
.toolbar .el-button + .el-button { margin-left: 0; }
.muted { color: var(--el-text-color-secondary); font-size: 12px; margin-left: 6px; }
.form-hint { margin-left: 12px; }
</style>
