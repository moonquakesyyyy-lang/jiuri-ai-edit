<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import { ArrowDown, ArrowUp, Download, Plus, Save, Table2, Trash2, X } from 'lucide-vue-next';
import type { CanvasStoryboardRow } from '@/types/creation-canvas';

const props = defineProps<{
  open: boolean;
  title: string;
  rows: CanvasStoryboardRow[];
  readOnly?: boolean;
}>();

const emit = defineEmits<{
  (e: 'close'): void;
  (e: 'save', rows: CanvasStoryboardRow[]): void;
}>();

const dialogEl = ref<HTMLDialogElement | null>(null);
const draftRows = ref<CanvasStoryboardRow[]>([]);

const SHOT_SIZES = ['大远景', '远景', '全景', '中景', '近景', '特写', '大特写'];
const CAMERA_MOVES = ['固定', '推进', '拉远', '摇镜', '跟拍', '环绕', '升降', '手持微晃'];

function makeRow(index: number): CanvasStoryboardRow {
  return {
    id: `shot-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`,
    shot_no: `S${String(index + 1).padStart(2, '0')}`,
    shot_size: '中景',
    camera_move: '推进',
    visual: '',
    dialogue: '',
    character: '',
    duration_sec: 4,
    notes: '',
  };
}

const totalDuration = computed(() =>
  draftRows.value.reduce((acc, row) => acc + (Number.isFinite(Number(row.duration_sec)) ? Math.max(0, Number(row.duration_sec)) : 0), 0),
);

function addRow() {
  draftRows.value.push(makeRow(draftRows.value.length));
}

function removeRow(idx: number) {
  draftRows.value.splice(idx, 1);
  resequence();
}

function moveRow(idx: number, delta: -1 | 1) {
  const target = idx + delta;
  if (target < 0 || target >= draftRows.value.length) return;
  const copy = [...draftRows.value];
  const [item] = copy.splice(idx, 1);
  copy.splice(target, 0, item);
  draftRows.value = copy;
  resequence();
}

function resequence() {
  draftRows.value.forEach((r, i) => {
    r.shot_no = `S${String(i + 1).padStart(2, '0')}`;
  });
}

function exportCsv() {
  const header = ['镜号', '景别', '运镜', '画面描述', '口播/台词', '出镜角色', '时长(秒)', '备注'];
  const esc = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`;
  const lines = [
    header.map(esc).join(','),
    ...draftRows.value.map((r) =>
      [r.shot_no, r.shot_size, r.camera_move, r.visual, r.dialogue, r.character, r.duration_sec, r.notes || ''].map(esc).join(','),
    ),
  ];
  const blob = new Blob(['\ufeff' + lines.join('\n')], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `${(props.title || '分镜表').replace(/[\\/:*?"<>|]+/g, '_')}.csv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function handleSave() {
  const cleaned = draftRows.value.map((r, i) => ({
    ...r,
    shot_no: r.shot_no.trim() || `S${String(i + 1).padStart(2, '0')}`,
    duration_sec: Math.max(0.5, Number(r.duration_sec) || 3),
  }));
  emit('save', cleaned);
  emit('close');
}

watch(
  () => props.open,
  async (val) => {
    await nextTick();
    const el = dialogEl.value;
    if (!el) return;
    if (val) {
      draftRows.value = props.rows.length
        ? JSON.parse(JSON.stringify(props.rows))
        : [makeRow(0), makeRow(1), makeRow(2)];
      if (!el.open) {
        if (typeof el.showModal === 'function') el.showModal();
        else el.setAttribute('open', 'true');
      }
    } else if (el.open) {
      if (typeof el.close === 'function') el.close();
      else el.removeAttribute('open');
    }
  },
  { immediate: true },
);
</script>

<template>
  <dialog
    ref="dialogEl"
    class="ch-dialog sb-dialog"
    data-testid="storyboard-sheet-dialog"
    @cancel.prevent="emit('close')"
  >
    <div class="sb-shell">
      <header class="sb-header">
        <div class="sb-head-left">
          <Table2 :size="18" aria-hidden="true" />
          <h3>{{ title || '分镜表' }}</h3>
          <span class="sb-stat" data-testid="storyboard-sheet-summary">
            共 {{ draftRows.length }} 镜 · 总计 {{ totalDuration.toFixed(1) }} 秒
          </span>
        </div>
        <div class="sb-head-right">
          <button type="button" class="sb-btn" data-testid="storyboard-export-csv" @click="exportCsv">
            <Download :size="14" aria-hidden="true" />导出 CSV
          </button>
          <button
            v-if="!readOnly"
            type="button"
            class="sb-btn"
            data-testid="storyboard-add-row"
            @click="addRow"
          >
            <Plus :size="14" aria-hidden="true" />新增一镜
          </button>
          <button
            v-if="!readOnly"
            type="button"
            class="sb-btn sb-btn-primary"
            data-testid="storyboard-save-btn"
            @click="handleSave"
          >
            <Save :size="14" aria-hidden="true" />保存到画布
          </button>
          <button type="button" class="sb-close" aria-label="关闭分镜表" @click="emit('close')">
            <X :size="17" aria-hidden="true" />
          </button>
        </div>
      </header>

      <div class="sb-table-wrap">
        <table class="sb-table">
          <thead>
            <tr>
              <th style="width: 68px">镜号</th>
              <th style="width: 96px">景别</th>
              <th style="width: 96px">运镜</th>
              <th style="min-width: 240px">画面内容与构图</th>
              <th style="min-width: 200px">口播 / 角色台词</th>
              <th style="width: 120px">角色锚点</th>
              <th style="width: 82px">时长(秒)</th>
              <th style="min-width: 140px">备注</th>
              <th v-if="!readOnly" style="width: 96px">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(row, idx) in draftRows" :key="row.id" :data-testid="`sb-row-${idx}`">
              <td><input v-model="row.shot_no" type="text" class="sb-cell-in sb-mono" :disabled="readOnly" /></td>
              <td>
                <select v-model="row.shot_size" class="sb-cell-in" :disabled="readOnly">
                  <option v-for="s in SHOT_SIZES" :key="s" :value="s">{{ s }}</option>
                </select>
              </td>
              <td>
                <select v-model="row.camera_move" class="sb-cell-in" :disabled="readOnly">
                  <option v-for="m in CAMERA_MOVES" :key="m" :value="m">{{ m }}</option>
                </select>
              </td>
              <td><textarea v-model="row.visual" rows="2" class="sb-cell-ta" placeholder="主体动作、光影、道具细节" :disabled="readOnly" /></td>
              <td><textarea v-model="row.dialogue" rows="2" class="sb-cell-ta" placeholder="同期声 / 旁白台词" :disabled="readOnly" /></td>
              <td><input v-model="row.character" type="text" class="sb-cell-in" placeholder="主角名" :disabled="readOnly" /></td>
              <td><input v-model.number="row.duration_sec" type="number" min="0.5" max="60" step="0.5" class="sb-cell-in sb-mono" :disabled="readOnly" /></td>
              <td><input v-model="row.notes" type="text" class="sb-cell-in" placeholder="转场 / 音效" :disabled="readOnly" /></td>
              <td v-if="!readOnly" class="sb-row-ops">
                <button type="button" class="sb-icon-btn" title="上移" :disabled="idx === 0" @click="moveRow(idx, -1)">
                  <ArrowUp :size="13" aria-hidden="true" />
                </button>
                <button type="button" class="sb-icon-btn" title="下移" :disabled="idx === draftRows.length - 1" @click="moveRow(idx, 1)">
                  <ArrowDown :size="13" aria-hidden="true" />
                </button>
                <button type="button" class="sb-icon-btn sb-icon-danger" title="删除" @click="removeRow(idx)">
                  <Trash2 :size="13" aria-hidden="true" />
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
.sb-dialog {
  width: min(1240px, 95vw);
  height: min(820px, 90vh);
  padding: 0;
  border: 0;
  border-radius: 18px;
  background: #ffffff;
  color: #0f172a;
  box-shadow: 0 28px 80px rgba(15, 23, 42, 0.28);
  overflow: hidden;
}
.sb-shell {
  display: flex;
  flex-direction: column;
  height: 100%;
}
.sb-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 18px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
  background: #f8fafc;
}
.sb-head-left,
.sb-head-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.sb-head-left h3 { margin: 0; font-size: 15px; font-weight: 650; }
.sb-stat {
  font-size: 12px;
  color: #475569;
  background: #e2e8f0;
  padding: 2px 9px;
  border-radius: 999px;
  font-variant-numeric: tabular-nums;
}
.sb-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 12px;
  border-radius: 9px;
  border: 1px solid rgba(15, 23, 42, 0.12);
  background: #ffffff;
  color: #1e293b;
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
}
.sb-btn:hover { background: #f1f5f9; }
.sb-btn-primary {
  background: #0f172a;
  border-color: #0f172a;
  color: #ffffff;
  font-weight: 600;
}
.sb-btn-primary:hover { background: #1e293b; }
.sb-close {
  width: 30px;
  height: 30px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: #64748b;
  display: grid;
  place-items: center;
  cursor: pointer;
}
.sb-close:hover { background: #e2e8f0; color: #0f172a; }

.sb-table-wrap {
  flex: 1;
  overflow: auto;
  padding: 0;
}
.sb-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.sb-table thead th {
  position: sticky;
  top: 0;
  z-index: 2;
  text-align: left;
  padding: 10px 10px;
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
  border-bottom: 1px solid rgba(15, 23, 42, 0.1);
}
.sb-table tbody td {
  padding: 6px 8px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.06);
  vertical-align: top;
}
.sb-table tbody tr:hover { background: #f8fafc; }
.sb-cell-in,
.sb-cell-ta {
  width: 100%;
  box-sizing: border-box;
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 5px 7px;
  background: transparent;
  color: #0f172a;
  font: inherit;
  font-size: 12.5px;
  line-height: 1.45;
  resize: vertical;
}
.sb-cell-in:hover,
.sb-cell-ta:hover { border-color: rgba(15, 23, 42, 0.12); background: #ffffff; }
.sb-cell-in:focus,
.sb-cell-ta:focus { border-color: #2563eb; background: #ffffff; outline: none; }
.sb-mono { font-variant-numeric: tabular-nums; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
.sb-row-ops {
  display: flex;
  align-items: center;
  gap: 3px;
  padding-top: 8px !important;
}
.sb-icon-btn {
  width: 24px;
  height: 24px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #64748b;
  display: grid;
  place-items: center;
  cursor: pointer;
}
.sb-icon-btn:hover:not(:disabled) { background: #e2e8f0; color: #0f172a; }
.sb-icon-btn:disabled { opacity: 0.35; cursor: not-allowed; }
.sb-icon-danger:hover { background: #fee2e2; color: #dc2626; }
</style>
