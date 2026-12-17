import axios from "axios";
import { EventSourceParserStream } from "eventsource-parser/stream";
export const api = axios.create({ baseURL: "/api/v1", timeout: 35000 });
let auth = "";

// 与 FastAPI HTTPBasic 的 ASCII 解码保持一致，避免 btoa 抛错后登录页无反馈。
export function login(name: string, password: string) {
  if (name.includes(":") || /[^\x20-\x7e]/.test(name + password)) return false;
  auth = "Basic " + btoa(name + ":" + password);
  api.defaults.headers.common.Authorization = auth;
  return true;
}

export type Source = {
  source: string;
  version: string;
  schema_version: string;
  through_date: string;
  start_date: string;
  fields: string[];
  relations: string[];
  metrics: Record<string, string>;
  definitions: Record<string, string>;
  examples: Record<string, string>;
};

export type Query = {
  request_id: string;
  conversation_id: string;
  question: string;
  replay_of?: string;
};
type Plan = {
  metric: string;
  dimension: string;
  region: string | null;
  period: string;
  mode: string;
  comparison?: "mom" | "yoy" | null;
};
export type Result = {
  rows: Record<string, number | string | null>[];
  sql: string;
  params: unknown[];
  dates: string[];
  plan: Plan;
  truncated: boolean;
  chart?: "line" | "bar" | "pie";
  note?: string;
  run_id: string;
  batch_id?: string;
  schema_version?: string;
  through_date?: string;
  formula?: string;
  status?: "ok" | "empty" | "incomplete" | "undefined" | "truncated";
  complete?: boolean;
  baseline?: Result;
};
type Report = { summary: string; sections: Result[] };
type Turn = Query & { created_at: string };
export type Answer = Turn & {
  event: "result";
  message: string;
  error_code?: string;
  model?: "demo" | "live" | "fixed";
  elapsed_ms?: number;
} & (
    | { action: "query"; result: Result }
    | { action: "report"; result: Report }
    | { action: "error" | "unsupported" | "clarify"; result?: null }
  );
export type HistoryPacket = Answer | (Turn & { event: "pending" });

// 被服务端明确拒绝时应修正输入，无需轮询一个并未受理的请求。
export class Rejected extends Error {}

export async function ask(
  query: Query,
  progress: (label: string) => void,
): Promise<HistoryPacket> {
  const res = await fetch("/api/v1/queries/stream", {
    method: "POST",
    headers: { Authorization: auth, "Content-Type": "application/json" },
    body: JSON.stringify(query),
    signal: AbortSignal.timeout(40000),
  });
  if (res.status >= 400 && res.status < 500) {
    const body = await res.json().catch(() => ({}));
    if (res.status === 422)
      throw new Rejected(
        typeof body.detail === "string"
          ? body.detail
          : "请检查问题长度和输入内容。",
      );
    if (res.status === 409) throw new Rejected("请求冲突，请确认上一轮状态。");
    if (res.status === 401) throw new Rejected("身份验证失败，请重新登录。");
    throw new Rejected("无法访问所选会话或记录，请新建会话。");
  }
  if (!res.ok || !res.body) throw Error("请求失败");
  const reader = res.body
    .pipeThrough(new TextDecoderStream())
    .pipeThrough(new EventSourceParserStream())
    .getReader();
  let packet: HistoryPacket | undefined;
  try {
    // reader.done 是传输结束，只有协议 done 且已收到本轮结果或 pending 才算完整。
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw Error("连接中断");
      const data = JSON.parse(value.data);
      if (
        data.request_id !== query.request_id ||
        data.conversation_id !== query.conversation_id
      )
        throw Error("事件与本轮请求不一致");
      if (value.event === "done") {
        if (!packet) throw Error("缺少终态");
        return packet;
      }
      if (value.event !== data.event || packet) throw Error("事件顺序异常");
      if (value.event === "progress" && typeof data.label === "string")
        progress(data.label);
      else if (value.event === "result" || value.event === "pending")
        packet = data;
      else throw Error("未知事件");
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}
