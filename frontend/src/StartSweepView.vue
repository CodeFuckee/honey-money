<script setup>
// 任意起点胜率页（2026-12-07，/data/start-sweep）：月定投 ¥1000 ·
// 全史起点月 × 持有时长的盈利概率全景（含费 nom 口径，不止盈拿满赎回）。
// 数据 = 静态快照 fund_start_sweep_*（scripts/start_sweep_import.py 重跑
// 后刷新）；引擎口径与锚定见 backend/app/start_sweep.py 模块 docstring；
// 实验设计与执行序位次见知识库 25-projects/honey-money/
// 2026-12-07-start-point-win-rate-experiment-design.md。
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import DataTable from 'primevue/datatable'
import Column from 'primevue/column'
import * as echarts from 'echarts/core'
import { HeatmapChart, LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, VisualMapComponent,
         LegendComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([HeatmapChart, LineChart, GridComponent, TooltipComponent,
  VisualMapComponent, LegendComponent, CanvasRenderer])

const GRAY_MIN = 300                       // 与引擎常量同源（灰格阈值）
const H_LABEL = { 1: '持有1年', 3: '持有3年', 5: '持有5年', 10: '持有10年' }

const status = ref('loading')              // loading | ok | down
const detail = ref('')
const meta = ref({})
const cells = ref([])
const curve = ref([])

const pct1 = v => (v == null ? '—' : (v * 100).toFixed(1) + '%')
const pct2 = v => (v == null ? '—' : (v * 100).toFixed(2) + '%')
const pctFull = v => (v == null ? '—' : (v * 100).toFixed(2) + '%')

function ymLabel(ym) {
  return `${Math.floor(ym / 100)}-${String(ym % 100).padStart(2, '0')}`
}

async function load() {
  status.value = 'loading'
  try {
    const r = await fetch('/api/funds/dca/start-sweep')
    const body = await r.json()
    if (!r.ok) throw new Error(body?.detail || `HTTP ${r.status}`)
    if (body.status !== 'up') throw new Error(body.detail || '数据尚未生成')
    meta.value = body.meta || {}
    cells.value = body.cells || []
    curve.value = body.curve || []
    status.value = 'ok'
  } catch (e) {
    status.value = 'down'
    detail.value = e?.message ?? String(e)
  }
}

// ===== 热力图数据（灰格 n<GRAY_MIN 不上色）=====
const yms = computed(() => [...new Set(
  cells.value.filter(c => c.n >= GRAY_MIN).map(c => c.start_ym))]
  .sort((a, b) => a - b))
const horizons = computed(() => [...new Set(cells.value.map(c => c.h))]
  .sort((a, b) => a - b))
const heatData = computed(() => {
  const xi = new Map(yms.value.map((ym, i) => [ym, i]))
  const hi = new Map(horizons.value.map((h, i) => [h, i]))
  return cells.value.filter(c => c.n >= GRAY_MIN).map(c => ({
    value: [xi.get(c.start_ym), hi.get(c.h),
            Math.round(c.win_rate * 1000) / 10, c.n, c.med_xirr],
  }))
})

// ===== 最惨起点榜（每持有档胜率最低前 3，仅 n≥GRAY_MIN）=====
const worstRows = computed(() => {
  const byH = new Map()
  for (const c of cells.value) {
    if (c.n < GRAY_MIN) continue
    if (!byH.has(c.h)) byH.set(c.h, [])
    byH.get(c.h).push(c)
  }
  const rows = []
  for (const h of [...byH.keys()].sort((a, b) => a - b)) {
    for (const c of byH.get(h).sort((a, b) => a.win_rate - b.win_rate)
      .slice(0, 3)) rows.push(c)
  }
  return rows
})

// ===== 图表 =====
const heatEl = ref(null)
const heatChart = ref(null)
const curveEl = ref(null)
const curveChart = ref(null)

function ensureChart(chartRef, el) {
  if (!el) return null
  if (!chartRef.value) {
    chartRef.value = echarts.init(el)
  } else {
    chartRef.value.dispose()
    chartRef.value = echarts.init(el)
  }
  return chartRef.value
}

function renderCharts() {
  if (!cells.value.length) return
  const heat = ensureChart(heatChart, heatEl.value)
  if (heat) {
    window.__startSweepHeat = heat          // E2E 钩子（同 __learnChart 惯例）
    heat.setOption({
      tooltip: {
        formatter: p => {
          const [xi, yi, wr, n, mx] = p.value
          return `起点 ${ymLabel(yms.value[xi])} · ${H_LABEL[horizons.value[yi]]}`
            + `<br/>样本 n=${n}<br/>胜率 ${wr}% · 中位XIRR ${pct2(mx)}`
        },
      },
      grid: { left: 80, right: 24, top: 12, bottom: 76 },
      xAxis: { type: 'category', data: yms.value.map(ymLabel),
        axisLabel: { rotate: 45, fontSize: 10,
          interval: Math.max(0, Math.floor(yms.value.length / 26)) } },
      yAxis: { type: 'category',
        data: horizons.value.map(h => H_LABEL[h] || `${h}年`) },
      // dimension:2 —— value 共 5 维，visualMap 缺省取最后一维（med_xirr，
      // 值域 -0.1~0.18 全被钳到红色端 → 整图全红）；显式指向胜率%维
      visualMap: { min: 0, max: 100, dimension: 2, calculable: true,
        orient: 'horizontal',
        left: 'center', bottom: 2,
        inRange: { color: ['#fa4d56', '#ee9a51', '#42be65'] },
        text: ['胜率100%', '0%'], textStyle: { fontSize: 10 } },
      series: [{ type: 'heatmap', data: heatData.value,
        itemStyle: { borderWidth: 1, borderColor: 'rgba(128,128,128,0.25)' },
        emphasis: { itemStyle: { shadowBlur: 6, shadowColor: 'rgba(0,0,0,0.4)' } } }],
    }, true)
  }
  const cv = ensureChart(curveChart, curveEl.value)
  if (cv && curve.value.length) {
    cv.setOption({
      tooltip: { trigger: 'axis',
        valueFormatter: v => (v == null ? '—' : v + '%') },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 64, right: 64, top: 40, bottom: 30 },
      xAxis: { type: 'category',
        data: curve.value.map(c => H_LABEL[c.h] || `${c.h}年`) },
      yAxis: [
        { type: 'value', name: '胜率', min: 0, max: 100,
          axisLabel: { formatter: v => v + '%' } },
        { type: 'value', name: '中位XIRR',
          axisLabel: { formatter: v => v + '%' } },
      ],
      series: [
        { name: '胜率', type: 'line', smooth: true,
          data: curve.value.map(c =>
            Math.round(c.win_rate * 1000) / 10),
          itemStyle: { color: '#0f62fe' },
          label: { show: true, position: 'top', fontSize: 10,
            formatter: p => (p.value == null ? '—' : p.value + '%') } },
        { name: '中位XIRR(年化)', type: 'line', smooth: true, yAxisIndex: 1,
          data: curve.value.map(c =>
            Math.round(c.med_xirr * 10000) / 100),
          itemStyle: { color: '#42be65' },
          label: { show: true, position: 'bottom', fontSize: 10,
            formatter: p => (p.value == null ? '—' : p.value + '%') } },
      ],
    }, true)
  }
}

function onResize() {
  heatChart.value?.resize()
  curveChart.value?.resize()
}

onMounted(async () => {
  await load()
  if (status.value === 'ok') {
    await nextTick()
    renderCharts()
  }
  window.addEventListener('resize', onResize)
})
onUnmounted(() => window.removeEventListener('resize', onResize))
</script>

<template>
  <div>
    <div class="toolbar">
      <div>
        <h2 class="h1">任意起点胜率</h2>
        <p class="sub">月定投 ¥1000 · 权益白名单全市场 · 全史起点 × 持有时长的盈利概率（含费 nom · 不止盈拿满赎回）</p>
      </div>
      <div class="toolbar-right">
        <span v-if="status === 'ok'" class="tag-note">
          {{ meta.fund_count }} 只基金 · 明细 {{ ((meta.row_count || 0) / 10000).toFixed(0) }} 万行 ·
          数据右端 {{ meta.params?.data_end || '—' }} ·
          生成于 {{ (meta.generated_at || '').slice(0, 16).replace('T', ' ') }}</span>
      </div>
    </div>

    <div v-if="status === 'down'" class="card" style="margin-bottom: 14px">
      <p class="ss-note">数据尚未生成或服务不可达：{{ detail || '—' }}。
        运行 <span class="mono">scripts/start_sweep_import.py</span> 后刷新。</p>
    </div>

    <template v-else>
      <!-- 热力图：起点 × 持有时长 -->
      <div class="card" style="margin-bottom: 14px">
        <div class="ss-head">胜率热力图 · 哪个月开始 × 拿几年（样本 n ≥ {{ GRAY_MIN }} 才上色）</div>
        <div ref="heatEl" class="ss-heat"></div>
        <p class="ss-note">灰格（样本 n &lt; {{ GRAY_MIN }}）不显示：起点越早，活到今天的「老基金」越少，格子成分随起点漂移；
          在市宇宙存在幸存者偏差，结论只描述「活到今天的基金」。悬停查看样本量与中位年化。</p>
      </div>

      <!-- 胜率-时长曲线 -->
      <div class="card" style="margin-bottom: 14px">
        <div class="ss-head">拿多久才是胜负手 · 全起点合并的胜率与中位年化曲线</div>
        <div ref="curveEl" class="ss-curve"></div>
        <p class="ss-note">胜率 = 基金级 XIRR &gt; 0 的占比；中位XIRR 为同档全起点合并后的中位资金加权年化。
          同一持有档内起点之间可比；跨档比较看年化而非绝对收益。</p>
      </div>

      <!-- 最惨起点榜 -->
      <div class="card" style="margin-bottom: 14px">
        <div class="ss-head">最惨起点榜 · 每个持有档胜率最低的前 3 个月（n ≥ {{ GRAY_MIN }}）</div>
        <DataTable :value="worstRows" size="small" stripedRows
          :pt="{ tableContainer: { style: 'max-height: 320px' } }">
          <Column header="持有档">
            <template #body="s">{{ H_LABEL[s.data.h] || s.data.h + '年' }}</template>
          </Column>
          <Column header="起点月">
            <template #body="s"><span class="mono">{{ ymLabel(s.data.start_ym) }}</span></template>
          </Column>
          <Column header="样本 n" bodyClass="num-col">
            <template #body="s">{{ s.data.n }}</template>
          </Column>
          <Column header="胜率" bodyClass="num-col">
            <template #body="s">{{ pct1(s.data.win_rate) }}</template>
          </Column>
          <Column header="中位XIRR(年化)" bodyClass="num-col">
            <template #body="s">{{ pct2(s.data.med_xirr) }}</template>
          </Column>
          <Column header="中位绝对收益" bodyClass="num-col">
            <template #body="s">{{ pctFull(s.data.med_pr) }}</template>
          </Column>
        </DataTable>
      </div>

      <!-- 口径与免责 -->
      <div class="card">
        <div class="ss-head">口径与免责</div>
        <ul class="ss-notes">
          <li>策略：从起点月起每月首个净值日定投 ¥1000，拿满 H 年后全仓赎回（按笔持有天数阶梯赎回费），<b>不止盈</b>——退出规则固定，只看「起点 × 时长」两个变量；与《涨25%就卖》（止盈线六档对比）口径同源、变量不重叠。</li>
          <li>费率：nom 含费申购名义（申购外扣法 + 按笔阶梯赎回费），与主表回测一致；窗口 &lt; 90 天的 XIRR 记无效，不计入任何统计。</li>
          <li>宇宙：权益 8 类白名单 ∩ alive 45 天（{{ meta.params?.universe?.equity_pool ?? '—' }} → {{ meta.fund_count ?? '—' }} 只）；全史口径——近10年窗口下「持有10年」只有一个起点，起点维度会退化。</li>
          <li>引擎：月级快速模拟与主引擎 simulate_tp_variant(fixed_tp=1e9) 逐字段全等（单测锚定）；数据为历史回测静态快照，重跑 <span class="mono">scripts/start_sweep_import.py</span> 刷新。</li>
          <li>历史统计不构成投资建议；过去哪个月开始最惨，不代表未来那个月开始也会最惨。</li>
        </ul>
      </div>
    </template>
  </div>
</template>

<style scoped>
.ss-head {
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 8px;
}
.ss-heat {
  width: 100%;
  height: 340px;
}
.ss-curve {
  width: 100%;
  height: 280px;
}
.ss-note {
  font-size: 12px;
  opacity: 0.72;
  margin: 8px 2px 2px;
  line-height: 1.6;
}
.ss-notes {
  font-size: 12.5px;
  opacity: 0.82;
  margin: 4px 0 2px;
  padding-left: 18px;
  line-height: 1.9;
}
</style>
