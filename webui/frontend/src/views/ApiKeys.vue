<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { listKeys, createKey, revokeKey } from '@/api/museapi'
import { copyText, fmtTime } from '@/api/request'

const loading = ref(false)
const items = ref([])
const showCreate = ref(false)
const newName = ref('')
const creating = ref(false)
const created = ref('')      // 新建的密钥明文，只显示这一次
const origin = computed(() => window.location.origin)

async function load() {
  loading.value = true
  try {
    items.value = (await listKeys()).items || []
  } catch (e) {
    ElMessage.error('加载密钥失败: ' + e.message)
  } finally {
    loading.value = false
  }
}

async function create() {
  if (!newName.value.trim()) {
    ElMessage.warning('请填写密钥名称')
    return
  }
  creating.value = true
  try {
    const res = await createKey(newName.value.trim())
    items.value = res.items || []
    created.value = res.key
    newName.value = ''
    ElMessage.success('密钥已创建，请立即复制保存')
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    creating.value = false
  }
}

async function revoke(row) {
  await ElMessageBox.confirm(`停用后，使用「${row.name}」的项目将立即无法调用。`, '停用密钥', { type: 'warning' })
  try {
    items.value = (await revokeKey(row.id)).items || []
    ElMessage.success('已停用')
  } catch (e) {
    ElMessage.error(e.message)
  }
}

const snippet = computed(() =>
  [
    `curl ${origin.value}/v1/chat/completions \\`,
    `  -H "Authorization: Bearer ${created.value || 'msk_你的密钥'}" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -d '{"model":"muse-chat","messages":[{"role":"user","content":"你好"}]}'`,
  ].join('\n'),
)

onMounted(load)
</script>

<template>
  <div class="page">
    <el-card shadow="never">
      <template #header>
        <div class="head">
          <span class="section-title">API 密钥</span>
          <el-button type="primary" size="small" @click="showCreate = true">新建密钥</el-button>
        </div>
      </template>
      <el-alert type="info" :closable="false" show-icon class="note">
        <template #title>
          其他项目通过 <code>{{ origin }}/v1</code> 调用，请求头带 <code>Authorization: Bearer 密钥</code>。
          接口与 OpenAI 格式兼容：<code>/v1/chat/completions</code>、<code>/v1/images/generations</code>、<code>/v1/videos</code>、<code>/v1/models</code>。
        </template>
      </el-alert>
      <el-table :data="items" v-loading="loading" size="small" stripe>
        <el-table-column prop="name" label="名称" min-width="160" />
        <el-table-column prop="prefix" label="密钥前缀" width="140" />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="row.revoked_at ? 'info' : 'success'" size="small">{{ row.revoked_at ? '已停用' : '启用中' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" width="170">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="最近使用" width="170">
          <template #default="{ row }">{{ fmtTime(row.last_used_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="110" fixed="right">
          <template #default="{ row }">
            <el-button v-if="!row.revoked_at" size="small" type="danger" plain @click="revoke(row)">停用</el-button>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="showCreate" title="新建 API 密钥" width="560px" @closed="created = ''">
      <el-form label-width="80px">
        <el-form-item label="名称">
          <el-input v-model="newName" placeholder="例如：项目A" maxlength="60" @keyup.enter="create" />
        </el-form-item>
      </el-form>
      <div v-if="created" class="created">
        <div class="created-title">密钥明文（只显示这一次，请立即复制保存）</div>
        <el-input :model-value="created" readonly>
          <template #append><el-button @click="copyText(created)">复制</el-button></template>
        </el-input>
        <pre class="snippet">{{ snippet }}</pre>
      </div>
      <template #footer>
        <el-button @click="showCreate = false">关闭</el-button>
        <el-button v-if="!created" type="primary" :loading="creating" @click="create">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.page { display: flex; flex-direction: column; gap: 16px; }
.head { display: flex; align-items: center; justify-content: space-between; }
.section-title { font-weight: 600; }
.note { margin-bottom: 12px; }
.muted { color: var(--el-text-color-secondary); }
.created { margin-top: 8px; }
.created-title { font-size: 12px; color: var(--el-color-danger); margin-bottom: 6px; }
.snippet { margin-top: 12px; padding: 12px; background: var(--el-fill-color-light); border-radius: 6px; font-size: 12px; overflow: auto; }
</style>
