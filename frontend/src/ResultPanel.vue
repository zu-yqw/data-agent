<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted } from "vue";
import { ChartColumn, Table2, Code2 } from "lucide-vue-next";
import * as echarts from "echarts/core";
import { BarChart, LineChart, PieChart } from "echarts/charts";
import {
  GridComponent,
  TooltipComponent,
  LegendComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import type { Result } from "./api";
echarts.use([
  BarChart,
  LineChart,
  PieChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  CanvasRenderer,
]);
const props = defineProps<{ data: Result }>();
const tab = ref("chart");
const names: Record<string, string> = {
  product_id: "商品编号",
  sales: "支付销售额",
  margin: "商品毛利率",
  profit: "商品毛利",
  quantity: "销量",
  orders: "支付订单数",
  average: "客单价",
  day: "日期",
  month: "月份",
  region: "地区",
  category: "品类",
  product: "商品",
  total: "合计",
  previous: "基期值",
  change: "变化量",
  growth: "增长率 (%)",
  share: "占比 (%)",
  anomaly: "异常提示",
};
const metric = computed(() => props.data.plan.metric),
  dim = computed(() => props.data.plan.dimension);
const unit = computed(
  () =>
    (({ orders: "单", quantity: "件", margin: "%" }) as Record<string, string>)[
      metric.value
    ] || "元",
);
const label = computed(() =>
  dim.value === "total"
    ? names[metric.value]
    : names[dim.value] + names[metric.value],
);
const comparisonLabel = computed(() =>
  props.data.plan.mode === "yoy" || props.data.plan.comparison === "yoy"
    ? "同比"
    : "环比",
);
// 金额、比率使用服务端十进制文本。按整数部分加千分位，避免转浮点丢分。
function fmt(value: number | string | null) {
  if (value === null) return "—";
  if (typeof value === "number")
    return value.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
  if (!/^-?\d+(\.\d+)?$/.test(value)) return value;
  const [integer, fraction = ""] = value.split(".");
  const digits = fraction.replace(/0+$/, "");
  return (
    integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (digits ? "." + digits : "")
  );
}
const box = ref<HTMLDivElement>();
let instance: echarts.ECharts | undefined;
const observer = new ResizeObserver(() => instance?.resize());
function draw() {
  const d = props.data;
  if (!box.value || d.rows.length < 2) return;
  if (!instance) {
    instance = echarts.init(box.value);
    observer.observe(box.value);
  }
  const type =
    d.chart || (["day", "month"].includes(dim.value) ? "line" : "bar");
  const labels = d.rows.map((r) => String(r[dim.value]));
  // 只有图形坐标需要 Number。悬浮值仍取原始行。
  const values = d.rows.map((r) =>
    r[metric.value] === null ? null : Number(r[metric.value]),
  );
  const series = {
    type,
    name: names[metric.value],
    data: values,
    barMaxWidth: 48,
    symbolSize: 8,
    lineStyle: { width: 3 },
    itemStyle: { borderRadius: [5, 5, 0, 0] },
    areaStyle:
      type === "line"
        ? {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: "#2965ed42" },
              { offset: 1, color: "#2965ed01" },
            ]),
          }
        : undefined,
  };
  instance.setOption(
    {
      animationDuration: 400,
      color: [
        "#3066ed",
        "#14b8a6",
        "#f8b04b",
        "#936eed",
        "#f17470",
        "#67b6f6",
        "#78c47b",
        "#aab3ce",
      ],
      tooltip: {
        trigger: type === "pie" ? "item" : "axis",
        renderMode: "richText",
        valueFormatter: (_value: unknown, index: number) =>
          fmt(d.rows[index][metric.value]),
      },
      ...(type === "pie"
        ? {
            legend: { bottom: 0 },
            series: [
              {
                type,
                radius: ["38%", "63%"],
                center: ["50%", "44%"],
                data: values.map((value, i) => ({ value, name: labels[i] })),
              },
            ],
          }
        : {
            grid: {
              left: 12,
              right: 25,
              top: 22,
              bottom: 10,
              containLabel: true,
            },
            xAxis: {
              type: "category",
              data: labels,
              boundaryGap: type !== "line",
              axisTick: { show: false },
              axisLine: { show: false },
              axisLabel: { color: "#64748b", margin: 16, hideOverlap: true },
            },
            yAxis: {
              type: "value",
              axisLabel: { color: "#64748b" },
              splitLine: { lineStyle: { type: "dashed", color: "#e5eaf3" } },
            },
            series: [series],
          }),
    },
    true,
  );
}
watch(
  () => props.data,
  () => {
    tab.value = "chart";
    draw();
  },
  { flush: "post" },
);
onMounted(draw);
onUnmounted(() => {
  observer.disconnect();
  instance?.dispose();
});
</script>
<template>
  <article class="panel">
    <div class="row wrap">
      <div>
        <h3>
          {{ label }} <small> / {{ unit }}</small>
        </h3>
        <small
          >{{ data.dates[0] }} 至 {{ data.dates[1] }}（不含）
          {{ data.plan.region || "" }}</small
        >
      </div>
      <div class="tabs">
        <button
          v-for="[id, icon, title] of [
            ['chart', ChartColumn, '图表'],
            ['table', Table2, '数据'],
            ['sql', Code2, 'SQL'],
          ] as const"
          :key="id"
          :class="{ active: tab === id }"
          @click="tab = id"
        >
          <component :is="icon" :size="15" />{{ title }}
        </button>
      </div>
    </div>
    <p v-if="data.note">{{ data.note }}</p>
    <p v-if="data.baseline">
      {{ comparisonLabel }}基期 {{ data.baseline.dates[0] }} 至
      {{ data.baseline.dates[1] }}（不含）。 变化量为本期减基期。{{
        metric === "margin"
          ? "毛利率变化以百分点计。"
          : "基期为正时，增长率为变化量除以基期值。"
      }}
    </p>
    <small v-if="data.formula">{{ data.formula }}</small>
    <div v-if="!data.rows.length && tab !== 'sql'" class="empty">
      此区间无可展示记录
    </div>
    <div v-show="tab === 'chart'">
      <div v-if="data.rows.length === 1" class="kpi">
        {{ data.rows[0][dim] || "" }}
        <template v-if="data.rows[0][metric] === null">不可计算</template>
        <template v-else
          >{{ fmt(data.rows[0][metric]) }} <small>{{ unit }}</small></template
        >
      </div>
      <div v-show="data.rows.length > 1" class="plot" ref="box"></div>
    </div>
    <div
      v-if="
        (tab === 'table' && data.rows.length) ||
        (tab === 'chart' &&
          data.rows.some((r) => 'change' in r || 'anomaly' in r))
      "
      class="scroll"
    >
      <table>
        <thead>
          <tr>
            <th v-for="(_, k) of data.rows[0]" :key="k">{{ names[k] || k }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, i) in data.rows" :key="i">
            <td v-for="(_, k) of data.rows[0]" :key="k">{{ fmt(row[k]) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <pre
      v-if="tab === 'sql'"
    >批次 {{ data.batch_id || '未知' }} · 结构 {{ data.schema_version || '未登记' }}<template v-if="data.through_date"> · 截至 {{ data.through_date }}</template>
{{ data.sql }}

绑定参数  {{ data.params }}
查询编号  {{ data.run_id || "当前查询" }}<template v-if="data.baseline">

基期查询  {{ data.baseline.run_id }}
{{ data.baseline.sql }}
绑定参数  {{ data.baseline.params }}</template></pre>
    <p v-if="data.truncated">仅显示前 200 行，请缩小范围。</p>
  </article>
</template>
