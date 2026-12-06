<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { listMedia, deleteMedia, mediaContentUrl } from '@/api/museapi'
import { fmtTime } from '@/api/request'

const loading = ref(false)
const items = ref([])
const kind = ref('')

const isImage = (f) => (f.mime || '').startsWith('image/')
const isVideo = (f) => (f.mime || '').startsWith('video/')
const sizeText = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`)
const filtered = computed(() => (kind.value ? items.value.filter((f) => f.kind === kind.value) : items.value))
const counts = computed(() => ({
  image: items.value.filter((f) => f.kind === 'image').length,
  video: items.value.filter((f) => f.kind === 'video').length,
  file: items.value.filter((f) => f.kind === 'file').length,
}))

async function load() {
  loading.value = true
  try {
    items.value = (await listMedia({ limit: 200 })).items || []
  } catch (e) {
    ElMessage.error('加载媒体库失败: ' + e.message)
  } finally {
    loading.value = false
  }
}

async function remove(f) {
  await ElMessageBox.confirm(`删除文件 ${f.filename}？此操作不可恢复。`, '删除文件', { type: 'warning' })
  try {
    await deleteMedia(f.filename)
    ElMessage.success('已删除')
    await load()
  } catch (e) {
    ElMessage.error(e.message)
  }
}

onMounted(load)
</script>

<template>
  <div class="page">
    <el-card shadow="never" v-loading="loading">
      <template #header>
        <div class="head">
          <span class="section-title">媒体库</span>
          <div class="filters">
            <el-radio-group v-model="kind" size="small">
              <el-radio-button value="">全部 {{ items.length }}</el-radio-button>
              <el-radio-button value="image">图片 {{ counts.image }}</el-radio-button>
              <el-radio-button value="video">视频 {{ counts.video }}</el-radio-button>
              <el-radio-button value="file">其他 {{ counts.file }}</el-radio-button>
            </el-radio-group>
            <el-button size="small" @click="load">刷新</el-button>
          </div>
        </div>
      </template>

      <el-empty v-if="!filtered.length" description="还没有生成结果" :image-size="80" />
      <div v-else class="grid">
        <el-card v-for="f in filtered" :key="f.filename" shadow="hover" :body-style="{ padding: '8px' }" class="item">
          <div class="preview">
            <img v-if="isImage(f)" :src="mediaContentUrl(f.filename)" :alt="f.filename" loading="lazy" />
            <video v-else-if="isVideo(f)" :src="mediaContentUrl(f.filename)" controls preload="metadata" />
            <div v-else class="file-icon">文件</div>
          </div>
          <div class="meta">
            <div class="prompt" :title="f.prompt">{{ f.prompt || f.filename }}</div>
            <div class="muted">{{ fmtTime(f.created_at) }} · {{ sizeText(f.bytes) }}</div>
          </div>
          <div class="actions">
            <a :href="mediaContentUrl(f.filename)" target="_blank" class="link">打开</a>
            <el-button size="small" link type="danger" @click="remove(f)">删除</el-button>
          </div>
        </el-card>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.page { display: flex; flex-direction: column; gap: 16px; }
.head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
.section-title { font-weight: 600; }
.filters { display: flex; align-items: center; gap: 8px; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 12px; }
.item { margin: 0; }
.preview { height: 170px; display: flex; align-items: center; justify-content: center; background: var(--el-fill-color-light); border-radius: 6px; overflow: hidden; }
.preview img, .preview video { max-width: 100%; max-height: 170px; object-fit: contain; display: block; }
.file-icon { color: var(--el-text-color-secondary); font-size: 13px; }
.meta { padding: 8px 4px 0; }
.prompt { font-size: 13px; height: 36px; line-height: 18px; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
.muted { color: var(--el-text-color-secondary); font-size: 12px; margin-top: 4px; }
.actions { display: flex; justify-content: space-between; align-items: center; padding: 4px 4px 0; }
.link { font-size: 12px; color: var(--el-color-primary); text-decoration: none; }
</style>
