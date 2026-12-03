<script setup>
// BOLL 梯度回测页（2026-12-03）：下轨梯买 + 上穿中轨加仓 + 上轨清仓，
// 全市场逐股独立聚合「单笔期望 EV / 波动 / 回撤」，6 组配比矩阵横向对比。
// 独立组件挂载于 App.vue（/data/boll-ladder）——策略规则与指标口径见
// backend/app/boll_ladder.py 模块 docstring。
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import DataTable from 'primevue/datatable'
import Column from 'primevue/column'
import InputText from 'primevue/inputtext'
import InputNumber from 'primevue/inputnumber'
import Select from 'primevue/select'
import SelectButton from 'primevue/selectbutton'
import Checkbox from 'primevue/checkbox'
import Button from 'primevue/button'
import Paginator from 'primevue/paginator'
import Dialog from 'primevue/dialog'
import * as echarts from 'echarts/core'
import { BarChart, LineChart, ScatterChart } from 'echarts/charts'
import { DataZoomComponent, GridComponent, LegendComponent, TitleComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([BarChart, LineChart, ScatterChart, DataZoomComponent, GridComponent,
  LegendComponent, TitleComponent, TooltipComponent, CanvasRenderer])

async function apiJson(r) {
  try { return await r.json() }
  catch {
    throw new Error(`服务返回异常（HTTP ${r.status || '?'}，可能为网关超时或服务重启）`)
  }
}
// FastAPI 422 的 detail 是对象数组——统一折算成可读字符串（[object Object] 防御）
function detailText(body) {
  const d = body?.detail
  if (d == null) return `HTTP ${body?.status || '?'}`
  return typeof d === 'string' ? d : JSON.stringify(d)
}
function apiErrMsg(e) {
  if (e instanceof TypeError || /Failed to fetch|NetworkError|Load failed/i.test(String(e)))
    return '网络请求失败（后端不可达），请稍后重试'
  return e?.message ?? String(e)
}

const pct = v => (v == null ? '—' : (v * 100).toFixed(2) + '%')
const num = (v, d = 2) => (v == null ? '—' : Number(v).toFixed(d))
const RANGES = [{ label: '近 1 年', value: '1y' }, { label: '近 3 年', value: '3y' },
  { label: '近 5 年', value: '5y' }, { label: '全史', value: 'all' }]
const EXEC_MODES = [{ label: '次日开盘（正确）', value: 'next_open' },
  { label: '当日收盘（对照）', value: 'close' }]

// ===== 参数与方案（默认经 /defaults 拉取）=====
const params = ref({ range: '3y', window: 20, alpha: 2.0, drop_step_pct: 0.05,
  stop_loss_pct: 0.0, exec_mode: 'next_open', adjust: true })
const filters = ref({ exclude_st: true, min_bars: 60, include_delisted: true })
const showAdvanced = ref(false)
const schemes = ref([])
const schemeError = ref('')

function addScheme() {
  if (schemes.value.length >= 12) return
  schemes.value.push({ id: `custom_${Date.now().toString(36)}`,
    name: `自定义 ${schemes.value.length}`,
    w_low1: 0.3, w_low2: 0.2, w_mid: 0.5 })
}
function removeScheme(i) {
  if (schemes.value.length <= 1) return
  schemes.value.splice(i, 1)
}
function schemeWeightError(s) {
  const sum = (s.w_low1 || 0) + (s.w_low2 || 0) + (s.w_mid || 0)
  if (Math.abs(sum - 1) > 1e-6) return '三档权重之和须为 100%'
  if (s.w_low2 > 0 && !(s.w_low1 > 0)) return '第 2 梯须依赖第 1 梯（下轨1 > 0）'
  return ''
}
const schemesValid = computed(() =>
  schemes.value.length >= 1 && schemes.value.length <= 12
  && schemes.value.every(s => !schemeWeightError(s))
  && new Set(schemes.value.map(s => s.id)).size === schemes.value.length)

// ===== 运行态 =====
const starting = ref(false)
const startError = ref('')
const currentRunId = ref(null)
const run = ref(null)               // 当前查看的 run（详情含 summaries）
const runs = ref([])
const pollTimer = ref(null)
const PROGRESS_POLL_MS = 3000

const RUNNING_STATES = ['running', 'canceling']
const runInProgress = computed(() => run.value && RUNNING_STATES.includes(run.value.status))

async function loadRuns() {
  try {
    const r = await fetch('/api/boll-ladder/runs')
    const body = await apiJson(r)
    runs.value = body.runs || []
    if (body.status === 'down') startError.value = detailText(body)
  } catch (e) { startError.value = apiErrMsg(e) }
}

async function refreshRun(runId) {
  const r = await fetch(`/api/boll-ladder/runs/${runId}`)
  const body = await apiJson(r)
  if (body.status === 'down') { startError.value = detailText(body); return null }
  run.value = body
  if (RUNNING_STATES.includes(body.status)) {
    if (!pollTimer.value)
      pollTimer.value = setInterval(async () => {
        const b = await refreshRun(runId)
        if (b && !RUNNING_STATES.includes(b.status)) {
          clearInterval(pollTimer.value); pollTimer.value = null
          await loadRuns()
          await loadRows()
        }
      }, PROGRESS_POLL_MS)
  } else if (pollTimer.value) {
    clearInterval(pollTimer.value); pollTimer.value = null
  }
  return body
}

async function startRun() {
  startError.value = ''
  if (!schemesValid.value) { startError.value = '方案配置有误：' + schemeWeightError(schemes.value.find(schemeWeightError) || schemes.value[0]); return }
  const est = Math.round((params.value.range === 'all' ? 10 : params.value.range === '5y' ? 6 : params.value.range === '3y' ? 4 : 2))
  if (!window.confirm(
    `将启动全市场 BOLL 梯度回测：\n` +
    `· 区间 ${RANGES.find(r => r.value === params.value.range)?.label}、BOLL(${params.value.window}, ${params.value.alpha})\n` +
    `· 第 2 梯节流 ${pct(params.value.drop_step_pct)}、止损 ${params.value.stop_loss_pct > 0 ? pct(params.value.stop_loss_pct) : '关闭'}\n` +
    `· ${schemes.value.length} 组方案 × 全市场约 5000+ 只，预计 ${est}~${est * 3} 分钟\n\n确认启动？`)) return
  starting.value = true
  try {
    const r = await fetch('/api/boll-ladder/runs', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...params.value, filters: filters.value,
        schemes: schemes.value.map(s => ({ id: s.id, name: s.name,
          w_low1: s.w_low1, w_low2: s.w_low2, w_mid: s.w_mid })),
      }),
    })
    const body = await apiJson(r)
    if (!r.ok) throw new Error(detailText(body))
    currentRunId.value = body.run_id
    await loadRuns()
    await refreshRun(body.run_id)
  } catch (e) { startError.value = apiErrMsg(e) }
  finally { starting.value = false }
}

async function cancelRun() {
  if (!run.value) return
  if (!window.confirm('确认取消当前回测任务？已完成的个股行会保留、任务标 canceled。')) return
  try {
    await fetch(`/api/boll-ladder/runs/${run.value.id}/cancel`, { method: 'POST' })
    await refreshRun(run.value.id)
  } catch (e) { startError.value = apiErrMsg(e) }
}

async function viewRun(runId) {
  currentRunId.value = runId
  window.__bollLadderRunId = runId   // 深链接参数源（App.vue buildQuery 读取）
  rows.value = { status: 'loading', total: 0, rows: [] }
  await refreshRun(runId)
  if (run.value && !RUNNING_STATES.includes(run.value.status)) await loadRows()
}

// ===== 方案对比：聚合表 + 双图 =====
const summaries = computed(() => run.value?.summaries || [])
// 胜出高亮：期望/收益/胜率/夏普/卡玛取最大；波动/回撤取最小（仅正样本）
function bestIds(field, mode) {
  const vals = summaries.value
    .map(s => ({ id: s.scheme_id, v: s[field] }))
    .filter(x => x.v != null)
  if (!vals.length) return new Set()
  const target = mode === 'min'
    ? Math.min(...vals.map(x => x.v)) : Math.max(...vals.map(x => x.v))
  return new Set(vals.filter(x => x.v === target).map(x => x.id))
}
const bestEv = computed(() => bestIds('expectancy', 'max'))
const bestMeanRet = computed(() => bestIds('mean_total_return', 'max'))
const bestWinRate = computed(() => bestIds('win_rate', 'max'))
const bestMdd = computed(() => bestIds('mean_max_drawdown', 'min'))
const bestVol = computed(() => bestIds('mean_volatility', 'min'))
const bestSharpe = computed(() => bestIds('mean_sharpe', 'max'))
const bestCalmar = computed(() => bestIds('mean_calmar', 'max'))

const cmpChartEl = ref(null)
const cmpChart = ref(null)
const evChartEl = ref(null)
const evChart = ref(null)

function _ensureChart(chartRef, el) {
  if (!el) return null
  if (chartRef.value && chartRef.value.getDom() !== el) {
    chartRef.value.dispose()
    chartRef.value = null
  }
  if (!chartRef.value) chartRef.value = echarts.init(el)
  return chartRef.value
}

function renderCharts() {
  if (!summaries.value.length) return
  const names = summaries.value.map(s => s.scheme_name || s.scheme_id)
  const SCHEME_COLORS = ['#0f62fe', '#42be65', '#ff7d00', '#d4bbff',
    '#fa4d56', '#08bdba', '#ee5396', '#f1c21b', '#33b1ff', '#6fdc8c',
    '#ff7eb6', '#82cfff']
  const colors = summaries.value.map((s, i) => SCHEME_COLORS[i % SCHEME_COLORS.length])

  // EV 柱状图
  const ev = _ensureChart(evChart, evChartEl.value)
  if (ev) {
    ev.setOption({
      title: { text: '单笔期望 EV（全市场轮次池）', left: 'center', textStyle: { fontSize: 13 } },
      tooltip: { trigger: 'axis', valueFormatter: v => pct(v) },
      grid: { left: 60, right: 20, top: 40, bottom: 60 },
      xAxis: { type: 'category', data: names,
        axisLabel: { rotate: 20, fontSize: 10, interval: 0 } },
      yAxis: { type: 'value', axisLabel: { formatter: v => (v * 100).toFixed(1) + '%' } },
      series: [{ type: 'bar', data: summaries.value.map(s => s.expectancy),
        itemStyle: { color: p => (p.value >= 0 ? '#42be65' : '#fa4d56') },
        label: { show: true, position: 'top', fontSize: 10,
          formatter: p => p.value == null ? '—' : (p.value * 100).toFixed(2) + '%' } }],
    }, true)
  }
  // 风险收益散点：x=平均最大回撤（越左越小） y=均值总收益（越上越高），气泡=均值波动
  const cmp = _ensureChart(cmpChart, cmpChartEl.value)
  if (cmp) {
    const pts = summaries.value
      .filter(s => s.mean_max_drawdown != null && s.mean_total_return != null)
      .map((s, i) => ({
        name: s.scheme_name || s.scheme_id,
        value: [s.mean_max_drawdown, s.mean_total_return, s.mean_volatility],
        itemStyle: { color: colors[i % colors.length] },
      }))
    cmp.setOption({
      title: { text: '收益 × 回撤 × 波动（每方案一点，左上更优）', left: 'center', textStyle: { fontSize: 13 } },
      tooltip: { formatter: p => `${p.name}<br/>平均最大回撤 ${pct(p.value[0])}<br/>均值总收益 ${pct(p.value[1])}<br/>均值波动 ${pct(p.value[2])}` },
      grid: { left: 60, right: 30, top: 40, bottom: 50 },
      xAxis: { type: 'value', name: '平均最大回撤',
        axisLabel: { formatter: v => (v * 100).toFixed(0) + '%' } },
      yAxis: { type: 'value', name: '均值总收益',
        axisLabel: { formatter: v => (v * 100).toFixed(0) + '%' } },
      series: [{ type: 'scatter', data: pts,
        symbolSize: d => 10 + Math.sqrt(Math.max(d[2] || 0, 0)) * 40,
        label: { show: true, position: 'top', fontSize: 10, formatter: p => p.name } }],
    }, true)
  }
}

// 任务完成或切换历史任务时，待对比双图容器挂载后自动渲染
watch([() => run.value?.status, summaries], async ([status, list]) => {
  if (status === 'done' && list.length) {
    await nextTick()
    renderCharts()
  }
})

// ===== 个股明细（服务端分页/排序/搜索/退市过滤）=====
const activeSchemeId = ref('')
const rows = ref({ status: 'idle', total: 0, rows: [] })
const rowsPage = ref(0)
const rowsQuery = ref('')
const rowsDelisted = ref('all')
const rowsSort = ref({ field: 'total_return', order: -1 })
const ROWS_PAGE_SIZE = 50
const rowsTotalPages = computed(() =>
  Math.max(1, Math.ceil((rows.value.total || 0) / ROWS_PAGE_SIZE)))

async function loadRows() {
  if (!run.value || RUNNING_STATES.includes(run.value.status)) return
  if (!activeSchemeId.value) {
    activeSchemeId.value = summaries.value[0]?.scheme_id
    if (!activeSchemeId.value) return
  }
  rows.value = { status: 'loading', total: 0, rows: [] }
  try {
    const p = new URLSearchParams({
      scheme: activeSchemeId.value,
      sort: rowsSort.value.field || 'total_return',
      // FastAPI bool 查询参数不接受空串（422）——升序显式传 '0'（run 3 后用户实测排序回归）
      desc: rowsSort.value.order !== 1 ? '1' : '0',
      page: String(rowsPage.value), size: String(ROWS_PAGE_SIZE),
      delisted: rowsDelisted.value, q: rowsQuery.value.trim(),
    })
    const r = await fetch(`/api/boll-ladder/runs/${run.value.id}/rows?${p}`)
    const body = await apiJson(r)
    if (!r.ok) throw new Error(detailText(body))
    rows.value = { status: 'ok', total: body.total, rows: body.rows }
  } catch (e) {
    rows.value = { status: 'down', total: 0, rows: [], detail: apiErrMsg(e) }
  }
}

function onRowsPage(e) { rowsPage.value = e.page; loadRows() }
function onRowsSort(e) {
  rowsSort.value = { field: e.sortField || 'total_return', order: e.sortOrder ?? -1 }
  rowsPage.value = 0; loadRows()
}

function exportCsv() {
  if (!run.value || !activeSchemeId.value) return
  window.open(`/api/boll-ladder/runs/${run.value.id}/export?scheme=${encodeURIComponent(activeSchemeId.value)}`, '_blank')
}

// ===== 单股复盘弹窗 =====
const detail = ref(null)            // { code, name, ohlc, boll, equity, events, rounds_detail, metrics }
const detailLoading = ref(false)
const detailError = ref('')
const detailChartEl = ref(null)
const detailChart = ref(null)
const detailEquityEl = ref(null)
const detailEquityChart = ref(null)

async function openDetail(code) {
  detailError.value = ''
  detail.value = { code, name: code }        // 先开壳后填数
  detailLoading.value = true
  try {
    const r = await fetch(
      `/api/boll-ladder/runs/${run.value.id}/stock/${encodeURIComponent(code)}?scheme=${encodeURIComponent(activeSchemeId.value)}`)
    const body = await apiJson(r)
    if (!r.ok) throw new Error(detailText(body))
    if (body.status === 'down') throw new Error(detailText(body))
    detail.value = body
    await nextTick()
    renderDetailCharts()
  } catch (e) { detailError.value = apiErrMsg(e) }
  finally { detailLoading.value = false }
}

const EVENT_STYLE = {
  low1: { label: '下轨1买', color: '#0f62fe', symbol: 'triangle' },
  low2: { label: '下轨2买', color: '#4589ff', symbol: 'triangle' },
  mid: { label: '中轨加仓', color: '#42be65', symbol: 'triangle' },
  sell_upper: { label: '上轨清仓', color: '#fa4d56', symbol: 'diamond' },
  stop_loss: { label: '止损', color: '#da1e28', symbol: 'diamond' },
}

function renderDetailCharts() {
  const d = detail.value
  if (!d?.ohlc?.length) return
  const dates = d.ohlc.map(p => p[0])
  const dc = _ensureChart(detailChart, detailChartEl.value)
  if (dc) {
    const bollMid = d.boll.map(p => p[1])
    const bollUp = d.boll.map(p => p[2])
    const bollLow = d.boll.map(p => p[3])
    const markers = Object.entries(
      d.events.reduce((acc, e) => { (acc[e.kind] ||= []).push(e); return acc }, {}))
      .map(([kind, evs]) => ({
        name: EVENT_STYLE[kind]?.label || kind,
        type: 'scatter', symbol: EVENT_STYLE[kind]?.symbol || 'circle',
        symbolSize: 11,
        itemStyle: { color: EVENT_STYLE[kind]?.color || '#8d8d8d' },
        data: evs.map(e => ({
          value: [e.date, kind.startsWith('sell') || kind === 'stop_loss'
            ? e.price : e.price, e.kind],
          name: e.kind,
        })),
        tooltip: { formatter: p => `${EVENT_STYLE[p.value[2]]?.label || p.value[2]}<br/>${p.value[0]} @ ${p.value[1]}` },
        z: 10,
      }))
    detailChart.value.setOption({
      tooltip: { trigger: 'axis' },
      legend: { top: 0, data: ['收盘', 'BOLL上轨', 'BOLL中轨', 'BOLL下轨',
        ...Object.keys(d.events.reduce((a, e) => { (a[e.kind] = 1); return a }, {}))
          .map(k => EVENT_STYLE[k]?.label || k)] },
      grid: { left: 60, right: 30, top: 30, bottom: 50 },
      xAxis: { type: 'category', data: dates,
        axisLabel: { fontSize: 10, formatter: v => v.slice(2) } },
      yAxis: { type: 'value', scale: true },
      dataZoom: [{ type: 'inside' }, { type: 'slider', height: 18, bottom: 8 }],
      series: [
        { name: '收盘', type: 'line', data: d.ohlc.map(p => p[2]),
          showSymbol: false, lineStyle: { width: 1.4, color: '#161616' } },
        { name: 'BOLL上轨', type: 'line', data: bollUp, showSymbol: false,
          lineStyle: { width: 1, type: 'dashed', color: '#fa4d56' } },
        { name: 'BOLL中轨', type: 'line', data: bollMid, showSymbol: false,
          lineStyle: { width: 1, type: 'dotted', color: '#8d8d8d' } },
        { name: 'BOLL下轨', type: 'line', data: bollLow, showSymbol: false,
          lineStyle: { width: 1, type: 'dashed', color: '#0f62fe' } },
        ...markers,
      ],
    }, true)
  }
  const de = _ensureChart(detailEquityChart, detailEquityEl.value)
  if (de) {
    de.setOption({
      tooltip: { trigger: 'axis' },
      legend: { top: 0 },
      grid: { left: 60, right: 55, top: 30, bottom: 50 },
      xAxis: { type: 'category', data: dates,
        axisLabel: { fontSize: 10, formatter: v => v.slice(2) } },
      yAxis: [
        { type: 'value', scale: true, axisLabel: { formatter: v => v.toFixed(2) } },
        { type: 'value', axisLabel: { formatter: v => (v * 100).toFixed(0) + '%' } },
      ],
      dataZoom: [{ type: 'inside' }],
      series: [
        { name: '策略净值', type: 'line', data: d.equity.map(p => p[1]),
          showSymbol: false, lineStyle: { width: 1.6, color: '#0f62fe' } },
        { name: '回撤', type: 'line', yAxisIndex: 1, data: d.drawdown.map(p => p[1]),
          showSymbol: false, lineStyle: { width: 1, color: '#fa4d56' },
          areaStyle: { opacity: 0.15, color: '#fa4d56' } },
      ],
    }, true)
  }
}

function closeDetail() {
  detailChart.value?.dispose(); detailChart.value = null
  detailEquityChart.value?.dispose(); detailEquityChart.value = null
  detail.value = null
  detailError.value = ''
}

// ===== 生命周期 =====
onMounted(async () => {
  try {
    const r = await fetch('/api/boll-ladder/defaults')
    const body = await apiJson(r)
    params.value = { range: body.range, window: body.window, alpha: body.alpha,
      drop_step_pct: body.drop_step_pct, stop_loss_pct: body.stop_loss_pct,
      exec_mode: body.exec_mode, adjust: body.adjust }
    filters.value = { exclude_st: body.filters.exclude_st,
      min_bars: body.filters.min_bars,
      include_delisted: body.filters.include_delisted }
    schemes.value = body.schemes.map(s => ({ ...s }))
  } catch (e) { startError.value = apiErrMsg(e) }
  await loadRuns()
  // ?run= 深链接恢复（App.vue applyUrl 写入 __bollLadderRunId）
  const deepRunId = window.__bollLadderRunId
  if (deepRunId && runs.value.some(r => r.id === deepRunId)) await viewRun(deepRunId)
  window.addEventListener('resize', onResize)
})
function onResize() {
  cmpChart.value?.resize(); evChart.value?.resize()
  detailChart.value?.resize(); detailEquityChart.value?.resize()
}
onUnmounted(() => {
  if (pollTimer.value) clearInterval(pollTimer.value)
  window.removeEventListener('resize', onResize)
  cmpChart.value?.dispose(); evChart.value?.dispose()
  detailChart.value?.dispose(); detailEquityChart.value?.dispose()
})
</script>

<template>
  <div>
    <div class="toolbar">
      <div>
        <h2 class="h1">BOLL 梯度回测</h2>
        <p class="sub">全市场 A 股 · 下轨梯买 + 中轨突破加仓 + 上轨清仓 · 单笔期望 / 波动 / 回撤多方案对比</p>
      </div>
      <div class="toolbar-right">
        <span v-if="run && RUNNING_STATES.includes(run.status)" class="tag-note">
          任务 #{{ run.id }} 运行中 {{ run.done }}/{{ run.total || '?' }}</span>
      </div>
    </div>

    <!-- 参数 + 方案配置 -->
    <div class="card" style="margin-bottom: 14px">
      <div class="boll-config-grid">
        <div class="boll-form">
          <div class="boll-head">回测参数</div>
          <div class="boll-fields">
            <label>回测区间</label>
            <Select v-model="params.range" :options="RANGES" optionLabel="label"
              optionValue="value" class="boll-input" />
            <label>BOLL 窗口</label>
            <InputNumber v-model="params.window" :min="2" :max="250" class="boll-input" />
            <label>标准差倍数 α</label>
            <InputNumber v-model="params.alpha" :min="0.1" :max="10" :step="0.1" class="boll-input" />
            <label>第 2 梯节流（再跌）</label>
            <InputNumber v-model="params.drop_step_pct" :min="0.01" :max="0.5" :step="0.01"
              class="boll-input" :suffix="''" />
            <label>止损（0=关闭）</label>
            <InputNumber v-model="params.stop_loss_pct" :min="0" :max="0.9" :step="0.05"
              class="boll-input" />
            <label>撮合模式</label>
            <Select v-model="params.exec_mode" :options="EXEC_MODES" optionLabel="label"
              optionValue="value" class="boll-input" />
            <label>后复权</label>
            <Checkbox v-model="params.adjust" :binary="true" />
          </div>
          <div class="boll-adv-toggle">
            <button class="boll-link" @click="showAdvanced = !showAdvanced">
              {{ showAdvanced ? '▾' : '▸' }} 股票池过滤</button>
          </div>
          <div v-if="showAdvanced" class="boll-fields">
            <label>剔除 ST</label>
            <Checkbox v-model="filters.exclude_st" :binary="true" />
            <label>含退市股</label>
            <Checkbox v-model="filters.include_delisted" :binary="true" />
            <label>最少 K 线数</label>
            <InputNumber v-model="filters.min_bars" :min="0" :max="5000" class="boll-input" />
          </div>
          <p class="note">口径：T 日收盘出信号 → T+1 开盘成交（次日开盘模式）；整手（100 股）取整；
            买佣万 2.5 单边、卖出佣+印花税万 7.5 单边；权重按当前剩余现金分配。</p>
        </div>

        <div class="boll-schemes">
          <div class="boll-head">
            梯度方案（{{ schemes.length }}/12）
            <button class="boll-link" style="margin-left:auto" @click="addScheme">+ 添加方案</button>
          </div>
          <div v-for="(s, i) in schemes" :key="s.id" class="boll-scheme-row">
            <InputText v-model="s.name" class="boll-scheme-name" :placeholder="'方案名'" />
            <label>下轨1</label>
            <InputNumber v-model="s.w_low1" :min="0" :max="1" :step="0.1" :minFractionDigits="0"
              :maxFractionDigits="2" />
            <label>下轨2</label>
            <InputNumber v-model="s.w_low2" :min="0" :max="1" :step="0.05" :minFractionDigits="0"
              :maxFractionDigits="2" />
            <label>中轨</label>
            <InputNumber v-model="s.w_mid" :min="0" :max="1" :step="0.1" :minFractionDigits="0"
              :maxFractionDigits="2" />
            <span class="boll-scheme-err" v-if="schemeWeightError(s)">{{ schemeWeightError(s) }}</span>
            <button class="boll-link boll-del" title="删除该方案"
              @click="removeScheme(i)">✕</button>
          </div>
          <p class="note">规则：空仓破下轨买「下轨1」；已持仓再跌满节流阈值买「下轨2」（每轮至多一次）；
            持仓后收盘上穿中轨加「中轨」仓（每轮一次）；收盘触及上轨一次性清仓。
            纯中轨方案（下轨权重全 0）空仓上穿中轨直接开仓。</p>
        </div>
      </div>

      <div class="boll-actions">
        <Button label="启动全市场回测" icon="pi pi-play" :loading="starting"
          :disabled="starting || !schemesValid" @click="startRun" />
        <Button v-if="runInProgress" label="取消任务" icon="pi pi-times" severity="danger"
          outlined @click="cancelRun" />
        <span v-if="startError" class="boll-error">{{ startError }}</span>
      </div>
    </div>

    <!-- 历史回看 -->
    <div class="card" style="margin-bottom: 14px" v-if="runs.length">
      <div class="boll-head">历史回测</div>
      <div class="boll-history">
        <Select :modelValue="currentRunId" :options="runs" optionLabel="id" optionValue="id"
          placeholder="选择历史任务回看" class="boll-input" style="min-width: 260px"
          @update:modelValue="viewRun">
          <template #option="{ option }">
            <span>#{{ option.id }} · {{ option.range }} · {{ option.status }}
              · {{ new Date(option.created_at).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) }}</span>
          </template>
        </Select>
        <span v-if="run" class="tag-note">
          #{{ run.id }} · {{ run.status }} · 完成 {{ run.done }}/{{ run.total || '?' }}
          （失败 {{ run.failed }}、跳过 {{ run.skipped }}）</span>
      </div>
      <div v-if="runInProgress" class="boll-progress">
        <div class="boll-progress-bar">
          <div class="boll-progress-fill"
            :style="{ width: Math.round((run.done || 0) / (run.total || 1) * 100) + '%' }"></div>
        </div>
        <span>{{ Math.round((run.done || 0) / (run.total || 1) * 100) }}%</span>
      </div>
    </div>

    <!-- 运行中 / 空态 -->
    <div v-if="!run" class="card boll-empty">
      <p>配置参数与方案后点「启动全市场回测」；或从「历史回测」选择已完成任务回看对比。</p>
    </div>
    <div v-else-if="runInProgress" class="card boll-empty">
      <p>回测运行中：{{ run.done }}/{{ run.total || '?' }} 只已完成（每 {{ PROGRESS_POLL_MS / 1000 }} 秒自动刷新）。
        完成后自动展示方案对比。</p>
    </div>

    <!-- 方案对比 -->
    <template v-else-if="run.status === 'done' && summaries.length">
      <div class="card" style="margin-bottom: 14px">
        <div class="boll-head">方案横向对比（绿色 = 该列最优）</div>
        <DataTable :value="summaries" dataKey="scheme_id" size="small" stripedRows
          scrollable scrollDirection="both">
          <Column field="scheme_name" header="方案" frozen style="min-width: 170px">
            <template #body="{ data }">
              <button class="boll-link" @click="activeSchemeId = data.scheme_id; rowsPage = 0; loadRows()">
                {{ data.scheme_name }}</button>
            </template>
          </Column>
          <Column field="expectancy" header="单笔期望 EV">
            <template #body="{ data }">
              <span :class="{ 'boll-best': bestEv.has(data.scheme_id) }">{{ pct(data.expectancy) }}</span>
            </template>
          </Column>
          <Column field="win_rate" header="胜率">
            <template #body="{ data }">
              <span :class="{ 'boll-best': bestWinRate.has(data.scheme_id) }">{{ pct(data.win_rate) }}</span>
            </template>
          </Column>
          <Column field="profit_loss_ratio" header="盈亏比">
            <template #body="{ data }">{{ num(data.profit_loss_ratio) }}</template>
          </Column>
          <Column field="total_rounds" header="总轮次">
            <template #body="{ data }">{{ data.total_rounds?.toLocaleString?.() ?? data.total_rounds }}</template>
          </Column>
          <Column field="avg_hold_days" header="均持有天数">
            <template #body="{ data }">{{ num(data.avg_hold_days, 1) }}</template>
          </Column>
          <Column field="stop_loss_ratio" header="止损占比">
            <template #body="{ data }">{{ pct(data.stop_loss_ratio) }}</template>
          </Column>
          <Column field="mean_total_return" header="均值总收益">
            <template #body="{ data }">
              <span :class="{ 'boll-best': bestMeanRet.has(data.scheme_id) }">{{ pct(data.mean_total_return) }}</span>
            </template>
          </Column>
          <Column field="median_total_return" header="中位总收益">
            <template #body="{ data }">{{ pct(data.median_total_return) }}</template>
          </Column>
          <Column field="positive_stock_pct" header="正收益占比">
            <template #body="{ data }">{{ pct(data.positive_stock_pct) }}</template>
          </Column>
          <Column field="beat_buyhold_pct" header="跑赢持有">
            <template #body="{ data }">{{ pct(data.beat_buyhold_pct) }}</template>
          </Column>
          <Column field="mean_annual_return" header="均值年化">
            <template #body="{ data }">{{ pct(data.mean_annual_return) }}</template>
          </Column>
          <Column field="mean_volatility" header="均值波动">
            <template #body="{ data }">
              <span :class="{ 'boll-best': bestVol.has(data.scheme_id) }">{{ pct(data.mean_volatility) }}</span>
            </template>
          </Column>
          <Column field="mean_downside_vol" header="下行波动">
            <template #body="{ data }">{{ pct(data.mean_downside_vol) }}</template>
          </Column>
          <Column field="mean_max_drawdown" header="均值最大回撤">
            <template #body="{ data }">
              <span :class="{ 'boll-best': bestMdd.has(data.scheme_id) }">{{ pct(data.mean_max_drawdown) }}</span>
            </template>
          </Column>
          <Column field="p90_max_drawdown" header="P90 回撤">
            <template #body="{ data }">{{ pct(data.p90_max_drawdown) }}</template>
          </Column>
          <Column field="median_max_dd_days" header="中位回撤天数">
            <template #body="{ data }">{{ num(data.median_max_dd_days, 0) }}</template>
          </Column>
          <Column field="mean_sharpe" header="夏普">
            <template #body="{ data }">
              <span :class="{ 'boll-best': bestSharpe.has(data.scheme_id) }">{{ num(data.mean_sharpe) }}</span>
            </template>
          </Column>
          <Column field="mean_calmar" header="卡玛">
            <template #body="{ data }">
              <span :class="{ 'boll-best': bestCalmar.has(data.scheme_id) }">{{ num(data.mean_calmar) }}</span>
            </template>
          </Column>
          <Column field="mean_exposure" header="仓位利用率">
            <template #body="{ data }">{{ pct(data.mean_exposure) }}</template>
          </Column>
        </DataTable>
        <div v-if="run.benchmark" class="boll-benchmark">
          买入持有基准（同区间同池）：均值总收益 {{ pct(run.benchmark.mean_total_return) }} ·
          中位 {{ pct(run.benchmark.median_total_return) }} · 均值最大回撤 {{ pct(run.benchmark.mean_max_drawdown) }}
        </div>
        <p class="note" v-if="summaries[0]?.delisted">
          退市股对照组（防幸存者偏差）：{{ summaries[0].delisted.stock_count }} 只，
          均值总收益 {{ pct(summaries[0].delisted.mean_total_return) }}。</p>
      </div>

      <div class="card" style="margin-bottom: 14px">
        <div class="boll-charts">
          <div ref="evChartEl" class="boll-chart"></div>
          <div ref="cmpChartEl" class="boll-chart"></div>
        </div>
      </div>

      <!-- 个股明细 -->
      <div class="card">
        <div class="boll-head">
          个股明细 ——
          <span class="boll-scheme-inline">{{ summaries.find(s => s.scheme_id === activeSchemeId)?.scheme_name || activeSchemeId }}</span>
        </div>
        <div class="boll-filters">
          <InputText v-model="rowsQuery" placeholder="搜索代码/名称" class="boll-input"
            @keyup.enter="rowsPage = 0; loadRows()" />
          <Select v-model="rowsDelisted" :options="[
            { label: '全部', value: 'all' }, { label: '仅在市', value: 'exclude' },
            { label: '仅退市', value: 'only' }]" optionLabel="label" optionValue="value"
            class="boll-input" style="width: 120px" @change="rowsPage = 0; loadRows()" />
          <Button label="查询" size="small" @click="rowsPage = 0; loadRows()" />
          <Button label="导出 CSV" size="small" outlined icon="pi pi-download" @click="exportCsv" />
        </div>
        <DataTable :value="rows.rows" lazy paginator :rows="ROWS_PAGE_SIZE"
          :first="rowsPage * ROWS_PAGE_SIZE" :totalRecords="rows.total"
          :loading="rows.status === 'loading'" dataKey="code" stripedRows size="small"
          removableSort @page="onRowsPage" @sort="onRowsSort">
          <template #empty>
            <div class="browse-empty">
              {{ rows.status === 'down' ? '加载失败：' + (rows.detail || '')
                : rows.status === 'loading' ? '加载中…' : '该方案暂无个股数据' }}
            </div>
          </template>
          <Column field="code" header="代码" sortable style="width: 90px">
            <template #body="{ data }"><span class="mono">{{ data.code }}</span></template>
          </Column>
          <Column field="name" header="名称" style="width: 120px" />
          <Column field="delisted" header="退市" style="width: 60px">
            <template #body="{ data }">{{ data.delisted ? '是' : '' }}</template>
          </Column>
          <Column field="total_return" header="总收益" sortable style="width: 100px" bodyClass="num-col">
            <template #body="{ data }">
              <span v-if="data.total_return != null"
                :class="data.total_return >= 0 ? 'chg-up' : 'chg-down'">{{ pct(data.total_return) }}</span>
              <span v-else>—</span>
            </template>
          </Column>
          <Column field="annual_return" header="年化" sortable style="width: 95px" bodyClass="num-col">
            <template #body="{ data }">{{ pct(data.annual_return) }}</template>
          </Column>
          <Column field="volatility" header="波动" sortable style="width: 90px" bodyClass="num-col">
            <template #body="{ data }">{{ pct(data.volatility) }}</template>
          </Column>
          <Column field="downside_vol" header="下行波动" sortable style="width: 95px" bodyClass="num-col">
            <template #body="{ data }">{{ pct(data.downside_vol) }}</template>
          </Column>
          <Column field="max_drawdown" header="最大回撤" sortable style="width: 100px" bodyClass="num-col">
            <template #body="{ data }">{{ pct(data.max_drawdown) }}</template>
          </Column>
          <Column field="max_dd_days" header="回撤天数" sortable style="width: 90px" bodyClass="num-col">
            <template #body="{ data }">{{ data.max_dd_days ?? '—' }}</template>
          </Column>
          <Column field="sharpe" header="夏普" sortable style="width: 80px" bodyClass="num-col">
            <template #body="{ data }">{{ num(data.sharpe) }}</template>
          </Column>
          <Column field="calmar" header="卡玛" sortable style="width: 80px" bodyClass="num-col">
            <template #body="{ data }">{{ num(data.calmar) }}</template>
          </Column>
          <Column field="exposure" header="仓位利用率" sortable style="width: 95px" bodyClass="num-col">
            <template #body="{ data }">{{ pct(data.exposure) }}</template>
          </Column>
          <Column field="rounds_count" header="轮次" sortable style="width: 70px" bodyClass="num-col">
            <template #body="{ data }">{{ data.rounds_count ?? '—' }}</template>
          </Column>
          <Column field="win_rate" header="胜率" sortable style="width: 85px" bodyClass="num-col">
            <template #body="{ data }">{{ pct(data.win_rate) }}</template>
          </Column>
          <Column field="expectancy" header="期望" sortable style="width: 85px" bodyClass="num-col">
            <template #body="{ data }">{{ pct(data.expectancy) }}</template>
          </Column>
          <Column field="buyhold_return" header="买入持有" sortable style="width: 95px" bodyClass="num-col">
            <template #body="{ data }">{{ pct(data.buyhold_return) }}</template>
          </Column>
          <Column header="操作" style="width: 80px">
            <template #body="{ data }">
              <Button v-if="data.status === 'ok'" label="复盘" size="small" text
                @click="openDetail(data.code)" />
              <span v-else class="boll-fail" :title="data.reason">失败</span>
            </template>
          </Column>
        </DataTable>
        <p class="note">共 {{ rows.total?.toLocaleString?.() ?? rows.total }} 只 ·
          点击列头排序（服务端）、点「复盘」看单股 K 线 BOLL 轨道与买卖点。</p>
      </div>
    </template>

    <div v-else-if="run.status && run.status !== 'done'" class="card boll-empty">
      <p>任务终态：{{ run.status }}{{ run.error ? '（' + run.error + '）' : '' }}。
        可调整参数重新启动，或回看其他历史任务。</p>
    </div>

    <!-- 单股复盘弹窗 -->
    <Dialog :visible="!!detail" modal header="单股复盘" :style="{ width: 'min(1080px, 94vw)' }"
      @update:visible="closeDetail">
      <div v-if="detail">
        <div class="boll-detail-head">
          <span class="boll-detail-title">{{ detail.code }} {{ detail.name }}</span>
          <span v-if="detailLoading">加载中…</span>
          <span v-else-if="detailError" class="boll-error">{{ detailError }}</span>
          <template v-else-if="detail.metrics">
            <span>总收益 <b :class="detail.metrics.total_return >= 0 ? 'chg-up' : 'chg-down'">{{ pct(detail.metrics.total_return) }}</b></span>
            <span>轮次 {{ detail.metrics.rounds_count }}</span>
            <span>胜率 {{ pct(detail.metrics.win_rate) }}</span>
            <span>期望 {{ pct(detail.metrics.expectancy) }}</span>
            <span>最大回撤 {{ pct(detail.metrics.max_drawdown) }}</span>
            <span>波动 {{ pct(detail.metrics.volatility) }}</span>
            <span>买入持有 {{ pct(detail.metrics.buyhold_return) }}</span>
          </template>
        </div>
        <div ref="detailChartEl" class="boll-detail-chart"></div>
        <div ref="detailEquityEl" class="boll-detail-chart-sm"></div>
        <div v-if="detail.rounds_detail?.length" class="boll-rounds">
          <span v-for="(r, i) in detail.rounds_detail" :key="i" class="boll-round-chip"
            :class="r.ret >= 0 ? 'win' : 'lose'">
            轮{{ i + 1 }} {{ (r.ret * 100).toFixed(1) }}% · {{ r.days }}天</span>
        </div>
        <p class="note">轨道随窗口滚动；三角=买入（下轨1/下轨2/中轨加仓），菱形=清仓（上轨/止损）。</p>
      </div>
    </Dialog>
  </div>
</template>

<style>
/* BOLL 梯度回测页专属样式（Carbon 对齐、方角） */
.boll-config-grid { display: grid; grid-template-columns: minmax(280px, 1fr) minmax(380px, 1.6fr); gap: 20px; }
@media (max-width: 980px) { .boll-config-grid { grid-template-columns: 1fr; } }
.boll-head { font-weight: 600; font-size: 14px; margin-bottom: 10px; display: flex; align-items: center; gap: 8px; }
.boll-fields { display: grid; grid-template-columns: auto 1fr; gap: 6px 10px; align-items: center; font-size: 12px; }
.boll-fields label { color: #525252; }
.boll-input { width: 100%; }
.boll-adv-toggle { margin-top: 8px; }
.boll-link { background: none; border: none; color: #0f62fe; cursor: pointer; padding: 0; font-size: 12px; }
.boll-link:hover { text-decoration: underline; }
.boll-scheme-row { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; flex-wrap: wrap; font-size: 12px; }
.boll-scheme-row label { color: #525252; width: 38px; }
.boll-scheme-name { width: 130px; }
.boll-scheme-row .p-inputnumber { width: 76px; }
.boll-scheme-err { color: #da1e28; font-size: 11px; }
.boll-del { color: #da1e28; margin-left: auto; }
.boll-actions { margin-top: 14px; display: flex; align-items: center; gap: 10px; }
.boll-error { color: #da1e28; font-size: 12px; }
.boll-history { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.boll-progress { display: flex; align-items: center; gap: 10px; margin-top: 10px; }
.boll-progress-bar { flex: 1; height: 10px; background: #e0e0e0; }
.boll-progress-fill { height: 100%; background: #0f62fe; transition: width .5s; }
.boll-empty { color: #525252; text-align: center; padding: 30px; margin-bottom: 14px; }
.boll-best { background: #defbe6; padding: 2px 6px; font-weight: 600; }
.boll-benchmark { margin-top: 10px; font-size: 12px; color: #525252; }
.boll-charts { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
@media (max-width: 980px) { .boll-charts { grid-template-columns: 1fr; } }
.boll-chart { height: 300px; }
.boll-filters { display: flex; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; align-items: center; }
.boll-filters .boll-input { width: 200px; }
.boll-scheme-inline { color: #0f62fe; font-weight: 600; }
.boll-fail { color: #da1e28; font-size: 12px; cursor: help; }
.boll-detail-head { display: flex; gap: 16px; flex-wrap: wrap; align-items: center; font-size: 13px; margin-bottom: 10px; color: #525252; }
.boll-detail-title { font-weight: 600; font-size: 15px; color: #161616; }
.boll-detail-chart { height: 320px; }
.boll-detail-chart-sm { height: 180px; margin-top: 8px; }
.boll-rounds { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 10px; }
.boll-round-chip { font-size: 11px; padding: 3px 8px; border: 1px solid #e0e0e0; }
.boll-round-chip.win { color: #0e6027; background: #defbe6; border-color: #a7f0ba; }
.boll-round-chip.lose { color: #a2191f; background: #fff1f1; border-color: #ffc2c4; }
</style>
