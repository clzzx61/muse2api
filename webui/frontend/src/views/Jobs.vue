<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { listJobs, getJob, cancelJob, getServiceStatus } from '@/api/museapi'
import { fmtTime } from '@/api/request'

const loading = ref(false)
const items = ref([])
const total = ref(0)
const state = ref('')
const service = ref({})
const detail = ref(null)
const showDetail = ref(false)
const page = ref(1)
const pageSize = 30
let timer = null

const STATE = {
  queued: { text: '排队中', type: 'info' },
  running: { text: '执行中', type: 'warning' },
  succeeded: { text: '成功', type: 'success' },
  failed: { text: '失败', type: 'danger' },
  cancelled: { text: '已取消', type: 'info' },
}
const stateOf = (s) => STATE[s] || { text: s || '-', type: 'info' }
const KIND = { chat: '对话', image: '生图', video: '生视频' }

async function load() {
  loading.value = true
  try {
    const data = await listJobs({ limit: pageSize, offset: (page.value - 1) * pageSize, state: state.value })
    items.value = data.items || []
    service.value = data.service || {}
    if (page.value === 1) total.value = items.value.length
    else total.value = Math.max(total.value, (page.value - 1) * pageSize + items.value.length)
  } catch (e) {
    ElMessage.error('加载任务失败: ' + e.message)
  } finally {
    loading.value = false
  }
}

function search() {
  page.value = 1
  total.value = 0
  load()
}

async function openDetail(row) {
  try {
    detail.value = await getJob(row.id)
    showDetail.value = true
  } catch (e) {
    ElMessage.error(e.message)
  }
}

async function cancel(row) {
  try {
    const res = await cancelJob(row.id)
    if (res.ok) ElMessage.success('已请求取消')
    else ElMessage.warning('任务已结束，无法取消')
    await load()
  } catch (e) {
    ElMessage.error(e.message)
  }
}

const mediaUrl = (name) => `${import.meta.env.VITE_API_BASE || ''}/api/media/${encodeURIComponent(name)}/content`
const isImage = (f) => (f.mime || '').startsWith('image/')
const isVideo = (f) => (f.mime || '').startsWith('video/')
const duration = (row) => {
  if (!row.started_at || !row.finished_at) return '-'
  const s = Math.max(0, Math.round(row.finished_at - row.started_at))
  return s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${s % 60} 秒`
}
const hasMore = computed(() => items.value.length >= pageSize)

onMounted(() => {
  load()
  timer = setInterval(() => { if (!loading.value) load() }, 5000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <div class="page">
    <el-card shadow="never" class="block">
      <div class="bar">
        <span class="muted">
          对接方式：<b>{{ service.driver || '-' }}</b>　任务线程：{{ service.workers ?? '-' }}　排队中：{{ service.queued ?? 0 }}
        </span>
        <span class="muted">自动刷新，每 5 秒</span>
      </div>
    </el-card>

    <el-card shadow="never" class="block">
      <div class="head">
        <div class="filters">
          <el-select v-model="state" placeholder="全部状态" size="small" clearable style="width: 130px" @change="search">
            <el-option v-for="(v, k) in STATE" :key="k" :label="v.text" :value="k" />
          </el-select>
        </div>
        <el-button size="small" @click="search">刷新</el-button>
      </div>
      <el-table :data="items" v-loading="loading" size="small" stripe>
        <el-table-column label="类型" width="90">
          <template #default="{ row }">{{ KIND[row.kind] || row.kind }}</template>
        </el-table-column>
        <el-table-column prop="prompt" label="内容" min-width="260" show-overflow-tooltip />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="stateOf(row.state).type" size="small">{{ stateOf(row.state).text }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="account" label="使用账号" min-width="200" show-overflow-tooltip />
        <el-table-column label="耗时" width="110">
          <template #default="{ row }">{{ duration(row) }}</template>
        </el-table-column>
        <el-table-column label="创建时间" width="170">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="openDetail(row)">详情</el-button>
            <el-button
              v-if="row.state === 'queued' || row.state === 'running'" size="small" link type="danger" @click="cancel(row)"
            >取消</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div class="pager">
        <el-button size="small" :disabled="page <= 1" @click="page--; load()">上一页</el-button>
        <span class="muted">第 {{ page }} 页</span>
        <el-button size="small" :disabled="!hasMore" @click="page++; load()">下一页</el-button>
      </div>
    </el-card>

    <el-drawer v-model="showDetail" title="任务详情" size="520px">
      <template v-if="detail">
        <el-descriptions :column="1" size="small" border>
          <el-descriptions-item label="任务编号">{{ detail.id }}</el-descriptions-item>
          <el-descriptions-item label="类型">{{ KIND[detail.kind] || detail.kind }}</el-descriptions-item>
          <el-descriptions-item label="状态">{{ stateOf(detail.state).text }}</el-descriptions-item>
          <el-descriptions-item label="使用账号">{{ detail.account || '-' }}</el-descriptions-item>
          <el-descriptions-item label="会话编号">{{ detail.conversation_id || '-' }}</el-descriptions-item>
          <el-descriptions-item label="创建时间">{{ fmtTime(detail.created_at) }}</el-descriptions-item>
          <el-descriptions-item label="结束时间">{{ fmtTime(detail.finished_at) }}</el-descriptions-item>
        </el-descriptions>
        <div class="section">发送内容</div>
        <pre class="pre">{{ detail.prompt }}</pre>
        <template v-if="detail.state === 'succeeded'">
          <div class="section">回复文字</div>
          <pre class="pre">{{ detail.result?.text || '（无文字）' }}</pre>
          <div class="section">结果文件（{{ (detail.result?.outputs || []).length }}）</div>
          <div class="files">
            <div v-for="f in detail.result?.outputs || []" :key="f.filename" class="file">
              <img v-if="isImage(f)" :src="mediaUrl(f.filename)" :alt="f.filename" class="thumb" />
              <video v-else-if="isVideo(f)" :src="mediaUrl(f.filename)" controls class="thumb" />
              <a v-else :href="mediaUrl(f.filename)" target="_blank">{{ f.filename }}</a>
              <div class="muted small">{{ f.filename }} · {{ f.bytes }} 字节</div>
            </div>
          </div>
        </template>
        <template v-else-if="detail.state === 'failed' || detail.state === 'cancelled'">
          <div class="section">说明</div>
          <el-alert :type="detail.state === 'failed' ? 'error' : 'info'" :closable="false" show-icon
                    :title="`${detail.error_class || ''} ${detail.error || ''}`" />
        </template>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.page { display: flex; flex-direction: column; gap: 16px; }
.block { margin-bottom: 0; }
.bar { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
.head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; gap: 8px; }
.filters { display: flex; gap: 8px; }
.muted { color: var(--el-text-color-secondary); font-size: 12px; }
.small { font-size: 12px; }
.pager { display: flex; align-items: center; gap: 12px; justify-content: flex-end; margin-top: 12px; }
.section { font-weight: 600; margin: 16px 0 8px; }
.pre { white-space: pre-wrap; word-break: break-word; background: var(--el-fill-color-light); padding: 10px; border-radius: 6px; font-size: 13px; }
.files { display: flex; flex-wrap: wrap; gap: 12px; }
.file { width: 200px; }
.thumb { width: 200px; max-height: 200px; object-fit: contain; display: block; background: var(--el-fill-color); border-radius: 6px; }
</style>
