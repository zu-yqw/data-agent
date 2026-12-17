<script setup lang="ts">
import { computed, ref, shallowRef } from "vue";
import { isAxiosError } from "axios";
import {
  ChartNoAxesCombined,
  Database,
  MessageSquareText,
  Plus,
  ArrowUp,
  History,
  Check,
  ArrowRight,
  PanelLeft,
  Layers,
  RefreshCw,
  Eye,
  EyeOff,
} from "lucide-vue-next";
import {
  api,
  login,
  ask,
  Rejected,
  type HistoryPacket,
  type Answer,
  type Query,
  type Source,
} from "./api";
import ResultPanel from "./ResultPanel.vue";
const filter = ref("");
const statusName = {
  query: "问数",
  report: "报告",
  clarify: "待补充",
  unsupported: "不支持",
  error: "失败",
  pending: "处理中",
};
const sourceName = { demo: "规则演示", live: "大模型", fixed: "固定计划" };
function status(p: HistoryPacket) {
  return statusName[p.event === "pending" ? "pending" : p.action];
}
function recordTime(time: string) {
  return new Date(time)
    .toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" })
    .slice(0, 16);
}
const examples = [
  "近半年销售额趋势",
  "上月各商品销售额",
  "本月地区销量",
  "上月各商品毛利率",
  "生成本月经营报告",
];
const question = ref(""),
  title = ref(""),
  steps = ref<string[]>([]),
  answer = ref<Answer>(),
  busy = ref(false),
  error = ref("");
const mode = ref<"demo" | "live">(),
  page = ref("经营问数"),
  collapsed = ref(false),
  source = ref<Source>(),
  connection = ref("");
const conversation = ref<string>(crypto.randomUUID()),
  active = shallowRef<Query>(),
  history = ref<HistoryPacket[]>([]);
const matchingHistory = computed(() =>
  history.value.filter((p) =>
    [p.question, status(p), recordTime(p.created_at)].some((s) =>
      s.includes(filter.value.trim()),
    ),
  ),
);
const sections = computed(() => {
  const a = answer.value;
  if (a?.action === "report") return a.result.sections;
  return a?.action === "query" ? [a.result] : [];
});
const signed = ref(false),
  signing = ref(false),
  visiblePassword = ref(false),
  username = ref("admin"),
  password = ref("");
function logout() {
  location.reload();
}
async function init() {
  if (signing.value) return;
  signing.value = true;
  visiblePassword.value = false;
  error.value = "";
  username.value = username.value.trim();
  try {
    if (!username.value) {
      error.value = "请输入账号。";
      return;
    }
    if (!login(username.value, password.value)) {
      error.value =
        "演示账号和密码仅支持可打印的半角英文字符，账号不能含冒号。";
      return;
    }
    // 先用受保护的接口验证账号。登录阶段单独限时，避免连接异常时长时间无反馈。
    const options = { timeout: 10000 };
    source.value = (await api.get<Source>("/sources/demo/schema", options)).data;
    const [config, recent] = await Promise.all([
      api.get<{ mode: "demo" | "live" }>("/config", options),
      api.get<HistoryPacket[]>("/history", options),
    ]);
    mode.value = config.data.mode;
    history.value = recent.data;
    password.value = "";
    signed.value = true;
    if (mode.value === "demo") {
      const example = history.value.find(
        (p) =>
          p.event === "result" &&
          p.model === "demo" &&
          p.action === "query" &&
          p.question === examples[0] &&
          p.result.plan.dimension === "month" &&
          !p.result.plan.region &&
          p.result.batch_id === source.value?.version &&
          p.result.schema_version === source.value?.schema_version,
      );
      if (example) old(example);
      else await send(examples[0]);
    }
  } catch (err) {
    if (isAxiosError(err) && err.response?.status === 401)
      error.value = "账号或密码不正确，请检查字母顺序和大小写后重试。";
    else if (isAxiosError(err) && !err.response)
      error.value = "无法连接工作台，请确认本机服务已启动后重试。";
    else
      error.value = "工作台加载失败，请检查后端和数据库连接后重试。";
  } finally {
    signing.value = false;
  }
}

function fresh() {
  if (busy.value) return;
  page.value = "经营问数";
  active.value = undefined;
  answer.value = undefined;
  question.value = "";
  title.value = "";
  steps.value = [];
  error.value = "";
  conversation.value = crypto.randomUUID();
}
function receive(p: HistoryPacket, query: Query) {
  // 只允许当前界面的请求写回，迟到的恢复响应不能覆盖新查询。
  if (active.value !== query) return;
  if (
    p.request_id !== query.request_id ||
    p.conversation_id !== query.conversation_id
  )
    throw Error("响应与请求不匹配");
  if (p.event === "result" && p.error_code === "storage_error") {
    error.value = p.message;
    return;
  }
  history.value = [
    p,
    ...history.value.filter((old) => old.request_id !== p.request_id),
  ].slice(0, 30);
  if (p.event === "pending") {
    error.value = "任务尚未完成，请稍后再查。";
    return;
  }
  title.value = p.question;
  answer.value = p;
  error.value = "";
  active.value = undefined;
}
async function send(q: string, replayOf?: string) {
  if (busy.value || !q.trim()) return;
  // 重新执行从新会话开始，由服务端根据原请求取回已验证的查询条件。
  if (replayOf) conversation.value = crypto.randomUUID();
  const query: Query = {
    request_id: crypto.randomUUID(),
    conversation_id: conversation.value,
    question: q,
    replay_of: replayOf,
  };
  active.value = query;
  page.value = "经营问数";
  busy.value = true;
  error.value = "";
  answer.value = undefined;
  steps.value = [];
  title.value = q;
  question.value = "";
  try {
    const p = await ask(query, (label) => {
      if (active.value === query) steps.value.push(label);
    });
    receive(p, query);
  } catch (err) {
    if (err instanceof Rejected) {
      active.value = undefined;
      title.value = "";
      error.value = err.message;
    } else error.value = "连接中断，可按请求编号查询执行状态。";
  } finally {
    busy.value = false;
  }
}
async function recover() {
  const query = active.value;
  if (!query) return;
  try {
    const p = (await api.get<HistoryPacket>("/requests/" + query.request_id))
      .data;
    receive(p, query);
  } catch {
    if (active.value === query) error.value = "暂时无法读取这条记录。";
  }
}
function old(p: HistoryPacket) {
  fresh();
  title.value = p.question;
  conversation.value = p.conversation_id;
  if (p.event === "pending") {
    active.value = p;
    error.value = "任务尚未完成，请稍后再查。";
  } else answer.value = p;
}
async function test() {
  try {
    await api.post("/sources/demo/test");
    connection.value = "连接正常";
  } catch {
    connection.value = "连接失败";
  }
}
</script>
<template>
  <section v-if="!signed" class="login">
    <form @submit.prevent="init" :aria-busy="signing">
      <div class="brand">
        <b><ChartNoAxesCombined /></b>DataAgent
      </div>
      <h2>登录经营分析工作台</h2>
      <p>电商经营 · 模拟数据</p>
      <label for="username">账号</label>
      <input
        id="username"
        autocomplete="username"
        v-model="username"
        :readonly="signing"
        @input="error = ''"
        required
      />
      <label for="password">密码</label>
      <div class="password-field">
        <input
          id="password"
          :type="visiblePassword ? 'text' : 'password'"
          autocomplete="current-password"
          v-model="password"
          :readonly="signing"
          @input="error = ''"
          :aria-describedby="error ? 'login-error' : undefined"
          placeholder="请输入密码"
          required
        />
        <button
          type="button"
          :aria-label="visiblePassword ? '隐藏输入内容' : '显示输入内容'"
          :disabled="signing"
          @click="visiblePassword = !visiblePassword"
        >
          <EyeOff v-if="visiblePassword" /><Eye v-else />
        </button>
      </div>
      <p v-if="error" id="login-error" role="alert">{{ error }}</p>
      <button class="primary" type="submit" :disabled="signing">
        {{ signing ? "正在登录…" : "登录工作台" }}
      </button>
    </form>
  </section>
  <div v-else class="layout" :class="{ collapsed }">
    <aside>
      <div class="brand">
        <b><ChartNoAxesCombined /></b>DataAgent
      </div>
      <button class="new" @click="fresh" :disabled="busy">
        <Plus />新建会话
      </button>
      <nav>
        <button
          v-for="[name, icon] in [
            ['经营问数', MessageSquareText],
            ['数据源与指标', Database],
          ] as const"
          :key="name"
          :class="{ chosen: page === name }"
          @click="page = name"
        >
          <component :is="icon" />{{ name }}
        </button>
      </nav>
      <div class="recent"><History :size="16" /> 最近 30 轮</div>
      <input
        class="filter"
        v-model="filter"
        placeholder="搜索问题、日期或状态"
      />
      <div class="history-list">
        <button
          class="past"
          :title="p.created_at"
          v-for="p in matchingHistory"
          :key="p.request_id"
          @click="old(p)"
          :disabled="busy"
        >
          {{ p.question }}
          <span>{{ status(p) }} · {{ recordTime(p.created_at) }}</span>
        </button>
      </div>
      <footer>
        <i></i>{{ username }} <button @click="logout">退出</button>
      </footer>
    </aside>
    <main>
      <header>
        <div class="flex">
          <button aria-label="切换导航" @click="collapsed = !collapsed">
            <PanelLeft /></button
          >工作空间 <small>/</small> {{ page }}
        </div>
        <div class="flex">
          <span class="tag">{{
            mode === "live" ? "大模型模式" : "规则演示"
          }}</span>
          <span class="avatar">DA</span>
        </div>
      </header>
      <div class="content">
        <template v-if="page === '经营问数'">
          <div class="row wrap">
            <h1>经营问数</h1>
            <small class="flex"
              ><Database :size="15" /> 模拟数据更新至
              {{ source?.through_date }}</small
            >
          </div>
          <form @submit.prevent="send(question)">
            <small v-if="mode === 'live'" class="notice"
              >问题和相关历史条件可能发送给外部模型并产生费用。仅限模拟业务，请勿输入密钥或个人信息。</small
            >
            <textarea
              v-model="question"
              rows="2"
              maxlength="500"
              placeholder="描述你想分析的问题，例如「上月哪个商品销售额最高？」"
              @keydown.enter.exact="
                (e) => {
                  if (!e.isComposing) {
                    e.preventDefault();
                    send(question);
                  }
                }
              "
            ></textarea>
            <div class="row">
              <span class="flex muted"><Layers :size="16" /> 电商经营分析</span
              ><button class="primary" :disabled="busy || !question.trim()">
                分析 <ArrowUp :size="17" />
              </button>
            </div>
          </form>
          <div class="suggest">
            <button
              v-for="q in examples"
              :key="q"
              @click="send(q)"
              :disabled="busy"
            >
              {{ q }} <ArrowRight :size="13" />
            </button>
          </div>
          <div v-if="title" class="row wrap">
            <h2>{{ title }}</h2>
            <small v-if="busy">正在分析…</small>
          </div>
          <div class="steps">
            <span v-for="(s, i) in steps" :key="i"
              ><Check :size="13" /> {{ s }}</span
            >
          </div>
          <div v-if="error" class="panel">
            {{ error
            }}<button v-if="active" @click="recover">
              <RefreshCw />查看执行结果
            </button>
          </div>
          <div v-if="answer" class="row wrap">
            <p>
              {{ answer.message }}
              <small v-if="answer.created_at"
                >{{ answer.model ? sourceName[answer.model] : "历史记录" }} ·
                {{ recordTime(answer.created_at) }}
                <template v-if="answer.elapsed_ms != null">
                  · {{ answer.elapsed_ms }} ms</template
                ></small
              >
            </p>
            <button
              v-if="answer.result && sections[0]?.schema_version"
              @click="send(answer.question, answer.request_id)"
              :disabled="busy"
              title="按原条件新建会话并执行"
            >
              <RefreshCw :size="15" />重新查询
            </button>
            <small v-else-if="answer.result"
              >旧记录缺少结构版本，若需重新查询请新建会话并完整提问。</small
            >
          </div>
          <template v-if="answer?.result"
            ><ResultPanel
              v-for="(d, i) in sections"
              :data="d"
              :key="answer.request_id + i"
            />
            <small
              >销售额按支付时间统计，已分摊优惠，未扣退款。时间按上海时区计算。</small
            ></template
          >
        </template>
        <template v-else-if="source"
          ><h1>数据源与指标</h1>
          <div class="panel">
            <div class="row">
              <h3>电商经营库 · MySQL</h3>
              <button class="primary" @click="test">测试连接</button>
            </div>
            <p>
              {{ connection }} 批次 {{ source.version }} · 结构
              {{ source.schema_version }}
            </p>
            <p>
              模拟数据覆盖 {{ source.start_date }} 至 {{ source.through_date }}
            </p>
            <p>{{ source.relations.join("　 /　 ") }}</p>
            <pre>{{ source.fields.join(" · ") }}</pre>
          </div>
          <div class="panel">
            <h3>指标字典</h3>
            <p>
              每次查询支持一个指标、一个分组和最多一个地区。月报覆盖全部地区。
            </p>
            <div class="scroll">
              <table>
                <thead>
                  <tr>
                    <th>指标</th>
                    <th>标识</th>
                    <th>计算口径</th>
                    <th>示例问法</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(name, key) in source.metrics" :key="key">
                    <td>{{ name }}</td>
                    <td>{{ key }}</td>
                    <td>{{ source.definitions[key] }}</td>
                    <td>{{ source.examples[key] }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div></template
        >
      </div>
    </main>
  </div>
</template>
