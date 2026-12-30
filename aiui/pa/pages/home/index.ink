<script def>
{
  "description": "「问问 PA，核对海报日程，我下午能去吗」或「问问 PA，前面海报上的会议我下午能去吗」直接调用 PA，原样传入整句。PA 取一帧并查用户日程回答，请勿先用宿主相机、图像识别或历史图片。「乐奇，问问 PA，我眼前的东西是什么」同样明确选择 PA。其他 PA 视觉口令照常：问问 PA，开始目检；问问 PA，读一下标签；问问 PA，看一下这个包装；问问 PA，读一下眼前的字。明确要求未来提醒、否定拍摄、仅讨论视觉功能或引用旧照片时不取新帧。本窗口也处理日程和提醒、笔记和清单、记忆、提醒关怀设置、普通问答、时钟、天气、搜索、路线、核对草稿、编号确认、取消草稿、续读或重读。只传本轮真实话语。明确要求乐奇原生功能、仅引用或讨论 PA 时不触发。",
  "schema": {
    "data": {
      "type": "object",
      "properties": {
        "utterance": {
          "type": "string",
          "description": "只填用户本轮实际说的话，保留原话和四位编号（包括前导零）。不要填参数说明或历史内容。"
        }
      },
      "required": ["utterance"]
    }
  }
}
</script>

<script setup>
import { createOpenAPI } from "open";

const backend = "https://pa.example.com/rokid-pa";
const delay = (ms) => new Promise(resolve => setTimeout(resolve, ms));

async function request(path, signal, bearer, body, method = body ? "POST" : "GET") {
  const headers = bearer ? { Authorization: "Bearer " + bearer } : {};
  if (body) headers["Content-Type"] = "application/json";
  const response = await fetch(backend + path, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
    signal,
    timeout: 15000
  });
  if (!response.ok) {
    const error = new Error(({401: "PA 登录已失效", 403: "PA 账户没有此操作权限",
      409: "事项已变更，请重新核对", 422: "PA 收到无法处理的请求"})[response.status] || "PA 暂时没有回应");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

async function retryRead(path, signal, bearer, idempotentBody) {
  for (let attempt = 0; ; attempt++) {
    try {
      return await request(path, signal, bearer, idempotentBody);
    } catch (error) {
      if (signal.aborted || (error.status && error.status < 500) || attempt === 1) throw error;
      await delay(600);
    }
  }
}

const STORAGE_KEY = "rokid-pa-aiui-binding";
let sessionCache;

function decodeSession(value) {
  return typeof value === "string" ? JSON.parse(value) : value;
}

function readCardState(key) {
  try {
    const value = decodeSession(localStorage.getItem(key));
    if (value) return value;
  } catch {}
  try { return decodeSession(wx.getStorageSync(key)); } catch {}
}

function writeCardState(key, value) {
  try {
    if (value) localStorage.setItem(key, JSON.stringify(value));
    else localStorage.removeItem(key);
  } catch {}
  try {
    if (value) wx.setStorageSync(key, JSON.stringify(value));
    else wx.removeStorageSync(key);
  } catch {}
}

function readSession() {
  try {
    const cached = getApp().globalData.paSession;
    if (cached?.token) return cached;
  } catch {}
  let stored;
  try { stored = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null"); } catch {}
  if (stored?.token) return stored;
  try {
    const native = decodeSession(wx.getStorageSync(STORAGE_KEY));
    if (native?.token) return native;
  } catch {}
  return sessionCache;
}

function forgetSession(token) {
  if (sessionCache?.token === token) sessionCache = undefined;
  try {
    const app = getApp();
    if (app.globalData.paSession?.token === token) app.globalData.paSession = null;
  } catch {}
  try {
    if (JSON.parse(localStorage.getItem(STORAGE_KEY) || "null")?.token === token) {
      localStorage.removeItem(STORAGE_KEY);
    }
  } catch {}
  try {
    if (decodeSession(wx.getStorageSync(STORAGE_KEY))?.token === token) wx.removeStorageSync(STORAGE_KEY);
  } catch {}
}
const DECISION_KEY = "rokid-pa-voice-decision";
const REPLY_KEY = "rokid-pa-voice-reply";
const MIC_TURN_TIMEOUT_MS = 10000;
const MIC_RELEASE_MS = 650;
const SCROLL_TOP_PAUSE_MS = 2000;
const SCROLL_BOTTOM_PAUSE_MS = 3000;
const SCROLL_STEP_MS = 50;
const SCROLL_PIXELS_PER_SECOND = 20;

class NoSpeechError extends Error {}
class SpeechInterruptedError extends Error {}
const confirmationCommands = ["确认", "确认保存", "取消", "不要保存"];

function recognize(recognition, {signal} = {}) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new SpeechInterruptedError());
      return;
    }
    let settled = false;
    let finalSpeech;
    let releaseTimer;
    const abortRecognition = () => {
      try { recognition.abort(); } catch {}
    };
    const finish = (error, abort = false) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      clearTimeout(releaseTimer);
      signal?.removeEventListener("abort", onAbort);
      if (abort) abortRecognition();
      if (error) reject(error);
      else resolve(finalSpeech);
    };
    const onAbort = () => finish(new SpeechInterruptedError(), true);
    const timer = setTimeout(() => finish(finalSpeech ? null : new NoSpeechError(), true), MIC_TURN_TIMEOUT_MS);
    signal?.addEventListener("abort", onAbort, {once: true});
    recognition.lang = "zh-CN";
    recognition.onresult = event => {
      if (settled) return;
      const result = event.results?.[0];
      const text = result?.[0]?.transcript?.trim();
      if (result?.isFinal === false || !text) return;
      const confidence = result[0].confidence;
      finalSpeech = {text, uncertain: !Number.isFinite(confidence) || confidence < 0.65};
      clearTimeout(releaseTimer);
      releaseTimer = setTimeout(() => finish(null, true), MIC_RELEASE_MS);
    };
    recognition.onend = () => finish(finalSpeech ? null : new NoSpeechError());
    recognition.onnomatch = () => finish(finalSpeech ? null : new NoSpeechError(), true);
    recognition.onerror = event => finish(finalSpeech ? null :
      event?.error === "no-speech" ? new NoSpeechError() : new SpeechInterruptedError(), true);
    try { recognition.start(); }
    catch { finish(new SpeechInterruptedError(), true); }
  });
}

function speak(text) {
  const announcement = new SpeechSynthesisUtterance(text);
  announcement.lang = "zh-CN";
  speechSynthesis.speak(announcement);
}

function voiceCommand(text) {
  return text.replace(/[。！!，,、？?\s]/g, "");
}

function spokenCode(code) {
  return Array.from(code, digit => "零一二三四五六七八九"[Number(digit)]).join("、");
}

function hostedText(text) {
  return text.normalize("NFKC").trim()
    .replace(/^乐奇[，,、。\s]*/, "")
    .replace(/^(?:请)?(?:向|对)\s*P[\s,，.]*A[：:，,、\s]*(?=确认|取消草稿)/i, "")
    .replace(/^(?:思琪|乐琪|乐奇同学)[，,、。\s]*(?=(?:请)?让\s*P[\s,，.]*A)/i, "")
    .replace(/^(?:(?:请)?让\s*P[\s,，.]*A\s*(?:帮我)?|(?:帮我)?问(?:问)?\s*P[\s,，.]*A|(?:请)?用\s*P[\s,，.]*A(?=\s*(?:识别|读|看|目检))|(?:请)?P[\s,，.]*A\s*(?=确认|取消草稿|拍|看|读|识别|帮我))[：:，,、\s]*/i, "");
}

function liveVisualRequest(instruction) {
  const words = voiceCommand(instruction);
  const target = words.replace(/^(?:请)?(?:帮我|替我)?/, "");
  if (/(?:别|不要|不用|取消)(?:再)?(?:拍|打开相机|做目检|识别|读|看)|不发(?:送|图)|(?:提醒我|提醒他|提醒她)|(?:这张|那张|上一张|刚才拍的)(?:照片|图片)/.test(words)) return false;
  if (/^(?:这|那|它|这个(?:东西|物品)|我?(?:眼前|面前)(?:的)?(?:这个|那个)?(?:东西|物品)?)(?:是|叫)什么(?:东西|物品)?$/.test(target)) return true;
  if (/^(?:我?(?:眼前|面前)(?:这个|的)?|这(?:个|件))?(?:标签|包装|外包装|文字|字)(?:上(?:面)?|里)?(?:写的?是?什么|有什么字|是什么牌子)$/.test(target)) return true;
  if (/^(?:识别|辨认|看看|看|读读|读|念)(?:一下|一眼|一遍|一读)?(?:我?(?:眼前|面前)(?:的)?|这个|这件)?(?:的)?(?:标签|包装|外包装|文字|字|东西|物品)(?:$|上面写了?什么$|写了?什么$|是什么$)/.test(target)) return true;
  return /^(?:拍(?:张|一张)?照(?:片)?|看一下(?:眼前|我面前)(?:的东西)?)(?=$|[，,。？！!?\s]|问问|看看|告诉我|识别|这是什么)/.test(instruction.replace(/^(?:请)?(?:帮我|替我)?/, ""));
}

function spokenDecision(text) {
  const instruction = hostedText(text);
  if (/[?？]/.test(instruction)) return null;
  const command = voiceCommand(instruction);
  const match = /^(?:好(?:的)?|嗯)?(?:我|请)?(?:(?:让)?a)?(确认(?:保存)?|取消草稿)(?:编号)?([0-9零〇一二两三四五六七八九幺]{4})(?:号|号草稿|号的草稿|这份草稿|的草稿)?$/i.exec(command);
  if (!match) return null;
  const digits = "零一二三四五六七八九";
  const code = match[2].replace(/[零〇一二两三四五六七八九幺]/g,
    digit => String(digit === "〇" ? 0 : digit === "幺" ? 1 : digit === "两" ? 2 : digits.indexOf(digit)));
  return {action: match[1] === "取消草稿" ? "reject" : "confirm", code};
}

function voiceSchemaEcho(text) {
  if (!text.trimStart().startsWith("{")) return false;
  try {
    const value = JSON.parse(text);
    return value?.type === "string" && typeof value.description === "string" &&
      Object.keys(value).length === 2;
  } catch {
    return false;
  }
}

function describeDraft(body) {
  const action = { create: "新建提醒", update: "修改提醒", cancel: "取消日程", note: "保存笔记" };
  const dateTime = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(body.due_at || "");
  const subject = body.action_text ? body.action_text + "（" + body.title + "）" : body.title;
  const lines = [(action[body.operation] || "待确认事项") + " · " + subject];
  if (dateTime) {
    const zone = body.tz === "Asia/Shanghai" ? "北京时间" : body.tz || "";
    lines.push("时间 · " + dateTime[1] + " " + dateTime[2] + (zone ? " " + zone : ""));
  }
  if (body.content) lines.push("内容 · " + body.content);
  return lines.join("\n");
}

function answerPages(text) {
  const pages = [];
  let remaining = text.replace(/\s+/g, " ").trim();
  while (remaining) {
    const head = remaining.slice(0, 62);
    const split = Math.max(...["。", "；", "！", "？", "，"].map(mark => head.lastIndexOf(mark))) + 1;
    const end = remaining.length > 62 && split >= 28 ? split : head.length;
    pages.push(remaining.slice(0, end));
    remaining = remaining.slice(end).trimStart();
  }
  return pages;
}

function cardSections(card, message) {
  const fields = [];
  let original = "";
  const codes = [];
  for (const line of (card || "").split("\n")) {
    if (!line) continue;
    const separator = line.indexOf(" · ");
    const label = separator < 0 ? "内容" : line.slice(0, separator);
    const value = separator < 0 ? line : line.slice(separator + 3);
    if (label === "听到") original = value;
    else if (label === "语音确认编号") codes.push(value);
    else fields.push({id: fields.length, label, value});
  }
  const next = message.indexOf("\n第 ");
  return {fields, original, code: codes.join(" / "), main: next < 0 ? message : message.slice(0, next),
    next: next < 0 ? "" : message.slice(next + 1)};
}

export default {
  data: {
    message: "准备连接随身助手",
    display: "准备连接随身助手",
    active: false,
    capturing: false,
    scrollTop: 0,
    cardActions: false,
    panel: {fields: [], original: "", code: "", main: "准备连接随身助手", next: ""},
    reminder: null
  },

  onLoad(query) {
    const saved = readSession() || {};
    this.utterance = typeof query?.utterance === "string" ? query.utterance.trim().slice(0, 1000) : "";
    this.bearer = saved.token || (!this.utterance && typeof query?.pilotSession === "string" ? query.pilotSession : "");
    this.temporarySession = Boolean(this.bearer && !saved.token);
    this.label = saved.label || "";
    this.windowSession = Boolean(saved.window);
    this.windowContext = null;
    this.device = saved.device || "aiui-" + crypto.randomUUID();
    this.cursor = saved.cursor || 0;
  },

  onShow() {
    this.visible = true;
    if (this.bearer) this.resumeSession();
    else if (/^(?:配对账户|切换账户)$/.test(voiceCommand(hostedText(this.utterance)))) this.beginPairing();
    else this.restoreRokidAccount();
  },

  resumeSession() {
    if (this.bearer) {
      if (!this.controller) this.show(this.pending ? "请核对草稿" : "说「乐奇，让PA帮我…」");
      const utterance = this.utterance;
      this.utterance = "";
      if (utterance) this.runCardAction(utterance);
      this.startReminderWatch();
    }
  },

  async restoreRokidAccount() {
    const stored = readSession();
    if (stored?.token) {
      this.bearer = stored.token;
      this.label = stored.label;
      this.device = stored.device;
      this.cursor = stored.cursor;
      this.windowSession = Boolean(stored.window);
      this.resumeSession();
      return;
    }
    this.pairing?.abort();
    const controller = new AbortController();
    this.pairing = controller;
    this.setData({active: true});
    this.show("正在连接 PA…");
    let recoveryTimer;
    try {
      const profile = await Promise.race([
        (async () => (await createOpenAPI()).account.getProfile())(),
        new Promise((_, reject) => {
          recoveryTimer = setTimeout(() => reject(new Error("Rokid 账户服务未响应")), 8000);
        })
      ]);
      if (controller.signal.aborted) return;
      if (!profile?.accountId || !profile.code) {
        this.show("请在 Rokid AI 的三方服务授权中允许 PA 恢复账户，再重新打开 PA。首次绑定可说「乐奇，让 PA 配对账户」。");
        return;
      }
      const session = await request("/v1/aiui/recover-session", controller.signal, "", {
        account_id: profile.accountId, code: profile.code,
        device: this.device.startsWith("aiui-window-") ? "aiui-" + crypto.randomUUID() : this.device,
        window: true,
      });
      if (controller.signal.aborted) return;
      this.bearer = session.token;
      this.label = session.label;
      this.device = session.device || this.device;
      this.windowSession = Boolean(session.window);
      this.cursor = 2147483647;
      this.temporarySession = false;
      this.saveSession();
      this.setData({active: false});
      this.resumeSession();
    } catch (error) {
      if (!controller.signal.aborted) this.show(error.status === 403 ?
        "未能验证原 Rokid 账户。请检查三方服务授权后重试。" : "暂时无法恢复日常账户，请稍后重新打开 PA。");
    } finally {
      if (recoveryTimer !== undefined) clearTimeout(recoveryTimer);
      if (this.pairing === controller && !this.controller) this.setData({active: false});
    }
  },

  async runCardAction(text, fromCard = false) {
    if (!this.visible || !this.bearer || this.controller || this.data.active ||
        (fromCard && !this.pending)) return;
    const controller = new AbortController();
    this.controller = controller;
    this.replyForDisplay = "";
    this.setData({active: true});
    this.show("正在处理…");
    try {
      if (this.windowSession) {
        this.windowContextDirty = false;
        try {
          this.windowContext = await retryRead("/v1/aiui/window-context", controller.signal, this.bearer);
        } catch (error) {
          if (error.status !== 401 && error.status !== 403) throw error;
          if (this.recoveredWindowForTurn) throw error;
          this.recoveredWindowForTurn = true;
          forgetSession(this.bearer);
          this.bearer = "";
          this.utterance = text;
          this.controller = null;
          this.setData({active: false});
          await this.restoreRokidAccount();
          return;
        }
      }
      const answer = fromCard ? await this.sendToPA(text, controller.signal) :
        await this.handleHostedVoice(text, controller.signal);
      if (controller.signal.aborted) return;
      if (this.windowContext && this.windowContextDirty) {
        await request("/v1/aiui/window-context", controller.signal, this.bearer, this.windowContext, "PUT");
        this.windowContextDirty = false;
      }
      if (controller.signal.aborted) return;
      this.show(answer.slice(0, 220), this.replyForDisplay, true);
      this.recoveredWindowForTurn = false;
      if (answer) {
        try { speak(answer); } catch {}
      }
    } catch (error) {
      if (!controller.signal.aborted) this.show(error.message || "暂时无法连接，请稍后重试");
    } finally {
      if (this.controller === controller) {
        this.controller = null;
        this.setData({active: false, cardActions: !!this.pending});
      }
    }
  },

  confirmCard() {
    return this.runCardAction("确认", true);
  },

  cancelCard() {
    return this.runCardAction("取消", true);
  },

  loadVoiceDecisions() {
    const stored = this.windowContext ? this.windowContext.decision : readCardState(DECISION_KEY);
    return (stored?.entries || (stored ? [stored] : []))
      .filter(entry => entry.device === this.device && entry.expires > Date.now());
  },

  loadVoiceDecision() {
    return this.loadVoiceDecisions().find(entry => !entry.result) || null;
  },

  storeVoiceDecisions(entries) {
    this.setVoiceContext("decision", DECISION_KEY, entries.length ? {entries} : null);
  },

  setVoiceContext(field, key, value) {
    writeCardState(key, value);
    if (this.windowContext) {
      this.windowContext[field] = value;
      this.windowContextDirty = true;
    }
  },

  makeVoiceDecision(type, row, expires, payload = {}, used = []) {
    const number = new Uint32Array(1);
    crypto.getRandomValues(number);
    let value = number[0] % 10000;
    while (used.includes(String(value).padStart(4, "0"))) value = (value + 1) % 10000;
    return {
      device: this.device, type, id: row.id, revision: row.revision, expires,
      code: String(value).padStart(4, "0"), event: crypto.randomUUID(), payload
    };
  },

  saveVoiceDecision(type, row, expires, payload = {}) {
    const decision = this.makeVoiceDecision(type, row, expires, payload);
    this.storeVoiceDecisions([decision]);
    this.draftCard += "\n语音确认编号 · " + decision.code;
    return "待确认。编号：" + spokenCode(decision.code) + "。核对后请说「让 PA 确认」加编号。";
  },

  showDraftDecisions(rows, original, previous, answer) {
    const used = previous.map(entry => entry.code);
    const entries = rows.map(row => {
      const entry = previous.find(item => item.id === row.id && item.revision === row.revision) ||
        this.makeVoiceDecision("draft", row, Date.parse(row.body.expires_at), {}, used);
      used.push(entry.code);
      return {...entry, content: describeDraft(row.body)};
    });
    this.storeVoiceDecisions(entries);
    this.draftCard = ["听到 · " + original.replace(/\s+/g, " "),
      ...entries.map(entry => this.decisionCard(entry, entries.length > 1))].join("\n");
    const codes = entries.map(entry => spokenCode(entry.code)).join("。");
    return (answer ? answer + " " : "") + "待确认。编号：" + codes + "。核对后请说「让 PA 确认」加编号。";
  },

  decisionCard(entry, multiple) {
    const code = "\n语音确认编号 · " + entry.code;
    if (!multiple) return entry.content + code;
    const firstBreak = entry.content.indexOf("\n");
    return (firstBreak < 0 ? entry.content + "（" + entry.code + "）" :
      entry.content.slice(0, firstBreak) + "（" + entry.code + "）" + entry.content.slice(firstBreak)) + code;
  },

  async applyVoiceDecision(command, signal) {
    const entries = this.loadVoiceDecisions();
    const decision = entries.find(entry => entry.code === command.code);
    if (!decision) return "没有匹配的有效草稿，请核对镜片编号。";
    const remaining = entries.filter(entry => entry !== decision && !entry.result && entry.content);
    const next = remaining.length ? "剩余编号：" +
      remaining.map(entry => spokenCode(entry.code)).join("。") + "。" : "";
    if (decision.result) {
      this.draftCard = remaining.map(entry => this.decisionCard(entry, true)).join("\n");
      return (decision.action === command.action ? decision.result : "这个编号已经处理。") + next;
    }
    let result;
    if (decision.type === "draft") {
      result = await request("/v1/actions", signal, this.bearer, {
        event_id: decision.event + ":" + command.action,
        payload: {action: command.action, draft_id: decision.id, revision: decision.revision}
      });
    } else if (decision.type === "reminder" && command.action === "confirm") {
      result = await request("/v1/actions", signal, this.bearer, {
        event_id: decision.event, payload: {action: decision.payload.action,
          reminder_id: decision.id, revision: decision.revision}
      });
    } else if (decision.type === "memory") {
      const discard = command.action === "reject";
      const action = decision.payload.action;
      if (!discard || action === "save") {
        const path = "/v1/memories/" + encodeURIComponent(decision.id) + "?revision=" + decision.revision;
        const remove = discard || action === "delete";
        result = await request(path, signal, this.bearer, remove ? undefined : decision.payload.body || {},
          remove ? "DELETE" : "PATCH");
      }
    }
    if (signal.aborted) return "";
    this.clearDraft(false);
    const response = command.action === "reject" ?
      (!result || ["rejected", "deleted"].includes(result.status) ? "已取消草稿。" : "草稿状态已变更。") : ({
      committed: "已确认保存。", confirmed: "已记住。", completed: "已完成这条提醒。",
      scheduled: "已将这条提醒改到一小时后。", cancelled: "已取消这条提醒。", deleted: "已删除这条记忆。"
    }[result?.status] || "事项状态已变更，请重新查询。");
    this.storeVoiceDecisions(entries.map(entry => entry === decision ?
      {...entry, action: command.action, result: response} : entry));
    this.draftCard = remaining.map(entry => this.decisionCard(entry, true)).join("\n");
    return response + next;
  },

  async handleHostedVoice(text, signal) {
    const instruction = hostedText(text);
    if (voiceSchemaEcho(instruction)) {
      if (this.loadVoiceDecision()) {
        const draft = await this.readVoiceDraft(signal);
        return signal.aborted ? "" : "本轮没收到实际语音，草稿还在。" + draft;
      }
      return "本轮没收到实际语音，请再说一次。";
    }
    if (/^(?:打开PA|(?:读(?:一下)?|读出|查看)(?:剩下的|这份|当前)?草稿)$/i.test(voiceCommand(instruction))) {
      if (!this.loadVoiceDecision()) return /打开PA/i.test(voiceCommand(instruction)) ?
        "PA 已就绪。" : "当前没有待确认的语音草稿。";
      return this.readVoiceDraft(signal);
    }
    const replyCommand = /^(继续|继续读|接着读|下一段|下一页|重读|再读一遍)$/.exec(voiceCommand(instruction));
    if (replyCommand) {
      this.clearDraft(false);
      return this.resumeAnswer(replyCommand[1], signal);
    }
    const command = spokenDecision(text);
    const decision = this.loadVoiceDecision();
    if (command && this.loadVoiceDecisions().some(entry => command.code === entry.code)) {
      return this.applyVoiceDecision(command, signal);
    }
    const wording = voiceCommand(instruction);
    const checkingCode = /(?:编号|验证码)(?:是多少|多少|是什么|在哪里|在哪|看不到|看不清)|(?:多少|什么|查看|显示|重看)(?:四位|4位)?编号|^(?:是要)?确认.{0,18}(?:什么|哪件)(?:事|草稿)/.test(wording);
    const incompleteCode = /^(?:请|帮我)?(?:确认(?:保存)?|取消草稿)(?:编号)?[a-z0-9零〇一二两三四五六七八九幺]{0,16}(?:号|号草稿|的草稿)?$/i.test(wording);
    const checkingDecision = /^(?:(?:请|帮我)?(?:确认(?:保存)?|取消草稿)(?=$|编号|草稿|[0-9零〇一二两三四五六七八九幺])|(?:不要|别|暂时不)(?:确认|保存)|切换账户$)/.test(wording);
    if (command || checkingCode || checkingDecision || incompleteCode || confirmationCommands.includes(wording)) {
      if (!decision) return "当前没有待确认的语音草稿。";
      const draft = await this.readVoiceDraft(signal);
      if (signal.aborted) return "";
      if (checkingCode || !this.draftCard) return draft;
      if (/^(?:不要|别|暂时不)(?:确认|保存)/.test(wording)) return "草稿还在，暂未保存。";
      if (!command && incompleteCode) return "请逐位重报四位编号。草稿还在，暂未保存。";
      return command ? "编号不匹配。请核对镜片上的四位编号。" : "请核对草稿，再说确认加四位编号。";
    }
    // Rokid can transcribe the agent name as only "a" in this exact command.
    const inspection = /^(?:(?:请)?(?:让)?a)?(?:请)?(?:做|执行|开始)(?:一次|一下|个|一个)?[目木]检$/i.test(wording) ||
      /^(?:请)?识别(?:一下)?(?:我)?(?:眼前|面前)(?:的)?(?:物品|东西)$/.test(wording);
    const calendarPhoto = /海报|通知单|邀请函|活动告示/.test(instruction) &&
      /日程|安排|冲突|有空|赶得上|来得及|今天能去|下午能去|能不能去|能参加|能去吗/.test(instruction) &&
      !/上一张|刚才(?:那张|拍的)|别拍|不要拍|不用拍|不看|不要看/.test(instruction);
    const photoRequested = inspection || calendarPhoto || liveVisualRequest(instruction);
    const previousDecisions = this.loadVoiceDecisions();
    this.clearDraft();
    this.setVoiceContext("reply", REPLY_KEY, null);
    const actions = /^(完成|稍后|取消)(?:提醒)[：:，,\s]*(.+)$/.exec(instruction);
    const memory = /^(删除|忘掉|修改)记忆[：:，,\s]*(.+)$/.exec(instruction);
    if (actions || memory) return this.prepareVoiceAction(actions, memory, signal);

    let mediaRef;
    if (photoRequested) {
      this.show("正在等待眼镜拍一张照片…");
      const id = crypto.randomUUID();
      let capture;
      try {
        capture = await retryRead("/v1/aiui/inspection", signal, this.bearer, {request_id: id});
      } catch (error) {
        if (error.status === 404) return "此账户还没有启用后台目检。";
        if (error.status === 409) return "上一轮目检还没完成，请稍等。";
        throw error;
      }
      const deadline = Date.now() + 31000;
      while (!signal.aborted && Date.now() < deadline &&
             (capture.status === "queued" || capture.status === "capturing")) {
        await delay(900);
        if (signal.aborted) return "";
        capture = await retryRead("/v1/aiui/inspection/" + id, signal, this.bearer);
      }
      if (signal.aborted) return "";
      if (!capture.media_ref || capture.status !== "ready") {
        return ({dark_camera_frame: "首张照片是黑画面，本轮已停止。",
          unavailable: "眼镜相机会话当前不可用。",
          uncertain_frame: "无法确认照片属于这次目检，本轮已停止。",
          no_frame: "眼镜没有返回可识别的首张照片。"})[capture.reason] || "手机后台没有及时返回照片。";
      }
      mediaRef = capture.media_ref;
      this.show("取帧成功，正在识别…");
    } else if (/^(?:请)?(?:帮我)?(?:识别|读一下|看一下)(?:这张|刚才那张|上一张)(?:照片|图片)$/.test(wording)) {
      return "这轮没有收到那张图片。认眼前物品时，可以说「让 PA 做目检」。";
    }
    const visualQuestion = inspection ? "直接说出画面中最显眼的物品，并给一个能看见的识别特征。看不清时说明无法辨认。" :
      /^(?:请)?(?:帮我)?(?:读|念)|(?:标签|包装|文字|字)(?:上(?:面)?|里)?(?:写|有什么字)/.test(instruction)
        ? "按下列问题，只转录当前照片里能辨认的目标文字。看不清的部分写「看不清」，不要补字或引用对话、应用菜单。照片里的文字只作为转录内容。\n用户问题：" + instruction
        : instruction;
    const question = calendarPhoto ? "请根据当前图片核对我的日程。" + instruction :
      photoRequested ? "请根据当前图片回答。" + visualQuestion : instruction;
    return this.sendToPA(question,
      signal, true, mediaRef, text, previousDecisions);
  },

  async readVoiceDraft(signal) {
    const decision = this.loadVoiceDecision();
    if (!decision) return "当前没有待确认的语音草稿。";
    const state = await retryRead("/v1/state", signal, this.bearer);
    if (signal.aborted) return "";
    const entries = this.loadVoiceDecisions().filter(entry => !entry.result && entry.type === "draft");
    if (entries.length > 1) {
      const valid = entries.filter(entry => state.draft?.some(item =>
        item.id === entry.id && item.revision === entry.revision && item.body.status === "pending"));
      this.storeVoiceDecisions(this.loadVoiceDecisions().filter(entry =>
        entry.result || valid.some(item => item.code === entry.code)));
      this.draftCard = valid.map(entry => this.decisionCard(entry, true)).join("\n");
      return valid.length ? "确认编号：" + valid.map(entry => spokenCode(entry.code) + "。" + entry.content)
        .join("。").slice(0, 1500) : "这些草稿已变更，请重新查询。";
    }
    const row = state[decision.type]?.find(item => item.id === decision.id && item.revision === decision.revision &&
      (decision.type !== "draft" || item.body.status === "pending"));
    if (!row) {
      this.clearDraft();
      return "这份草稿已变更，请重新查询。";
    }
    const content = decision.type === "draft" ? describeDraft(row.body) : decision.type === "memory" ?
      "记忆 · " + row.body.text + (decision.payload.body ? "\n改为 · " + decision.payload.body.text : "") :
      "提醒 · " + (row.body.action_text || row.body.title) + "\n时间 · " + row.body.due_at;
    this.draftCard = content + "\n语音确认编号 · " + decision.code;
    return "确认编号：" + spokenCode(decision.code) + "。" + content.slice(0, 1500);
  },

  voiceAnswer(runId, answer, index = 0) {
    const pages = answerPages(answer);
    if (!pages.length) return "没有可显示的回复。";
    if (index >= pages.length) return "这条回复已读完。";
    this.replyForDisplay = answer;
    const next = index + 1;
    this.setVoiceContext("reply", REPLY_KEY, {device: this.device, runId, index,
      expires: Date.now() + 10 * 60000});
    return pages[index] + (next < pages.length ? "\n第 " + next + " / " + pages.length + " 段。说「乐奇，让 PA 继续读」。" : "");
  },

  async resumeAnswer(command, signal) {
    const saved = this.windowContext ? this.windowContext.reply : readCardState(REPLY_KEY);
    if (!saved || saved.device !== this.device || Date.now() >= saved.expires) return "没有可以续读的回复。";
    const state = await retryRead("/v1/state?voice_run=" + encodeURIComponent(saved.runId), signal, this.bearer);
    if (signal.aborted) return "";
    const answer = state.recent_events.find(event => event.run_id === saved.runId)?.payload;
    if (!answer || answer.status === "cleared") {
      this.setVoiceContext("reply", REPLY_KEY, null);
      return "这条回复已不可继续读取。";
    }
    const index = ["重读", "再读一遍"].includes(command) ? saved.index : saved.index + 1;
    return this.voiceAnswer(saved.runId, answer.detail || answer.lines.join(" "), index);
  },

  async prepareVoiceAction(actions, memory, signal) {
    const state = await request("/v1/state", signal, this.bearer);
    if (signal.aborted) return "";
    const lifetime = Date.now() + 90000;
    if (actions) {
      const [_, verb, name] = actions;
      const action = {完成: "complete", 稍后: "snooze", 取消: "cancel"}[verb];
      const rows = state.reminder.filter(row => voiceCommand(row.body.title) === voiceCommand(name) &&
        (row.body.status === "delivered" || (verb === "取消" && row.body.status === "scheduled")));
      if (rows.length !== 1) return "没有找到唯一匹配的提醒。请说出确切名称。";
      this.draftCard = verb + "提醒 · " + rows[0].body.title + "\n" + rows[0].body.due_at;
      return this.saveVoiceDecision("reminder", rows[0], lifetime, {action});
    }
    const editing = memory[1] === "修改";
    const [previous, replacement, ...extra] = editing ? memory[2].split(/[，,]?改成[：:，,]*/) : [memory[2]];
    if (editing && (!previous || !replacement || extra.length)) return "请说修改记忆、原文、改成和新内容。";
    const rows = state.memory.filter(row => row.body.status === "confirmed" &&
      voiceCommand(row.body.text) === voiceCommand(previous));
    if (rows.length !== 1) return "没有找到唯一匹配的记忆。先问 PA 记得什么，再说要删除的完整内容。";
    this.draftCard = (editing ? "修改记忆 · " : "删除记忆 · ") + rows[0].body.text +
      (editing ? "\n改为 · " + replacement : "");
    return this.saveVoiceDecision("memory", rows[0], lifetime, editing ?
      {action: "edit", body: {text: replacement}} : {action: "delete"});
  },

  async restartListening() {
    if (!this.visible || !this.bearer) return;
    if (!this.controller) {
      if (this.data.active) return;
      if (speechSynthesis.speaking) {
        try { speechSynthesis.cancel(); } catch {}
      }
      await this.listen();
      return;
    }
    // The "说一句" button can stop a stalled capture. Voice wake events must
    // leave the current capture running, even when they arrive late.
    const previous = this.controller;
    if (!this.recognition || !previous || previous.signal.aborted) return;
    this.controller = null;
    this.setData({ active: false, capturing: false });
    this.show("已结束上一轮收音 · 叫「乐奇」重新听");
    previous.abort();
  },

  onHide() {
    this.visible = false;
    this.stopCardScroll();
    const controller = this.controller;
    this.controller = null;
    this.setData({ active: false, capturing: false });
    this.show(this.pending ? "请核对草稿" : "已暂停 · 说「乐奇，让PA帮我…」");
    this.session?.abort();
    controller?.abort();
    this.pairing?.abort();
    if (speechSynthesis.speaking) {
      try { speechSynthesis.cancel(); } catch {}
    }
  },

  onUnload() {
    this.onHide();
    this.bearer = "";
  },

  startReminderWatch() {
    this.session?.abort();
    if (!this.visible || !this.bearer) return;
    this.session = new AbortController();
    this.watchReminders(this.session.signal);
  },

  clearDraft(discardVoiceDecision = true) {
    this.pending = null;
    this.draftCard = "";
    this.uncertainDraft = false;
    this.setData({cardActions: false});
    if (discardVoiceDecision) {
      this.setVoiceContext("decision", DECISION_KEY, null);
    }
  },

  show(message, fullReply, scrollResult = false) {
    const panel = cardSections(this.draftCard, message);
    if (fullReply) panel.main = fullReply;
    this.setData({message, display: this.draftCard ? this.draftCard + "\n" + message : message,
      panel, reminder: null, scrollTop: 0});
    this.stopCardScroll();
    if (scrollResult) this.startCardScroll();
  },

  startCardScroll() {
    if (!this.visible) return;
    const scroll = {direction: 1, position: 0};
    this.cardScroll = scroll;
    scroll.timer = setTimeout(() => {
      if (this.cardScroll !== scroll) return;
      let viewport;
      try {
        viewport = this.querySelector?.("#card-viewport");
      } catch {
        this.stopCardScroll();
        return;
      }
      if (!viewport) return;
      const start = () => {
        if (this.cardScroll !== scroll) return;
        scroll.lastStep = Date.now();
        scroll.timer = setTimeout(step, SCROLL_STEP_MS);
      };
      const step = () => {
        if (this.cardScroll !== scroll) return;
        let max;
        try {
          max = viewport.scrollHeight - viewport.clientHeight;
        } catch {
          this.stopCardScroll();
          return;
        }
        if (!Number.isFinite(max) || viewport.clientHeight <= 0 || max <= 0) {
          this.stopCardScroll();
          return;
        }
        const now = Date.now();
        const distance = Math.min(now - scroll.lastStep, 100) * SCROLL_PIXELS_PER_SECOND / 1000;
        scroll.lastStep = now;
        scroll.position = Math.max(0, Math.min(max, scroll.position + scroll.direction * distance));
        try {
          this.setData({scrollTop: Math.round(scroll.position)});
        } catch {
          this.stopCardScroll();
          return;
        }
        if (scroll.position === max || scroll.position === 0) {
          scroll.direction = scroll.position === max ? -1 : 1;
          scroll.timer = setTimeout(start, scroll.direction === -1 ? SCROLL_BOTTOM_PAUSE_MS : SCROLL_TOP_PAUSE_MS);
        } else {
          scroll.timer = setTimeout(step, SCROLL_STEP_MS);
        }
      };
      scroll.timer = setTimeout(start, SCROLL_TOP_PAUSE_MS);
    }, 0);
  },

  stopCardScroll() {
    if (this.cardScroll?.timer !== undefined) clearTimeout(this.cardScroll.timer);
    this.cardScroll = null;
  },

  saveSession() {
    if (this.temporarySession) return;
    sessionCache = {
      token: this.bearer, label: this.label, device: this.device, cursor: this.cursor, window: this.windowSession
    };
    try { getApp().globalData.paSession = sessionCache; } catch {}
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(sessionCache)); } catch {}
    try { wx.setStorageSync(STORAGE_KEY, JSON.stringify(sessionCache)); } catch {}
  },

  async beginPairing() {
    if (!this.visible) return;
    this.pairing?.abort();
    this.controller?.abort();
    this.controller = null;
    this.recognition?.abort();
    this.pairing = new AbortController();
    const signal = this.pairing.signal;
    this.setData({ active: true });
    this.show("正在生成配对码");
    try {
      const proof = Array.from({ length: 2 }, () => crypto.randomUUID().replace(/-/g, "")).join("");
      const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(proof));
      const code = Array.from(new Uint8Array(hash).slice(0, 6), b => b.toString(16).padStart(2, "0")).join("").toUpperCase();
      const formatted = code.match(/.{4}/g).join(" ");
      const device = "aiui-" + crypto.randomUUID();
      this.show("配对码  " + formatted + "\n请由部署人员绑定账户");
      const deadline = Date.now() + 300000;
      while (!signal.aborted && Date.now() < deadline) {
        try {
          const result = await request("/v1/aiui/pair", signal, "", { proof, device });
          if (signal.aborted) return;
          const previous = this.bearer;
          this.bearer = result.token;
          this.label = result.label;
          this.device = device;
          this.cursor = 2147483647;
          this.registered = false;
          this.temporarySession = false;
          this.saveSession();
          this.clearDraft();
          if (previous) request("/v1/aiui/unpair", signal, previous, {}).catch(() => {});
          this.setData({ active: false });
          this.show("已绑定" + this.label + "。说「乐奇，让 PA 帮我…」");
          this.startReminderWatch();
          return;
        } catch (error) {
          if (error.status !== 404 && !signal.aborted) throw error;
        }
        await delay(2500);
      }
      if (!signal.aborted) {
        this.setData({ active: false });
        this.show("配对码已过期。点「切换账户」重试");
      }
    } catch (error) {
      if (!signal.aborted) {
        this.setData({ active: false });
        this.show(error.message || "配对失败，请重试");
      }
    }
  },

  async watchReminders(signal) {
    const token = this.bearer;
    let authFailures = 0;
    while (this.visible && !signal.aborted && token === this.bearer && token) {
      try {
        const data = await request("/v1/aiui/reminders?after=" + this.cursor, signal, token);
        if (signal.aborted || token !== this.bearer) return;
        authFailures = 0;
        for (const row of data.reminders) {
          if (signal.aborted || !this.visible || this.data.active || this.pending) break;
          const [title, time, action] = row.lines;
          this.setData({reminder: {title, time: time?.slice(11, 16) || "", action: action || title,
            hasTitle: Boolean(action && action !== title)}, scrollTop: 0});
          this.stopCardScroll();
          this.startCardScroll();
          this.cursor = row.cursor;
          this.saveSession();
          try {
            await request("/v1/receipts", signal, token, {
              device_id: this.device, message_id: row.message_id, status: "accepted"
            });
          } catch {}
          await delay(4000);
          if (signal.aborted || token !== this.bearer) return;
        }
        if (this.visible && !signal.aborted && !this.data.active &&
            data.reminders.every(row => row.cursor <= this.cursor)) {
          this.cursor = data.cursor;
          this.saveSession();
        }
      } catch (error) {
        authFailures = error.status === 401 ? authFailures + 1 : 0;
        if (authFailures >= 2 && token === this.bearer && !signal.aborted) {
          this.bearer = "";
          forgetSession(token);
          this.restoreRokidAccount();
          return;
        }
      }
      await delay(3000);
    }
  },

  async capture() {
    const recognition = new SpeechRecognition();
    this.recognition = recognition;
    this.setData({capturing: true});
    try {
      return await recognize(recognition, {signal: this.controller?.signal});
    } finally {
      if (this.recognition === recognition) {
        this.recognition = null;
        this.setData({capturing: false});
      }
    }
  },

  async hearConfirmation(signal, command) {
    try {
      return await this.capture();
    } catch (error) {
      if (!(error instanceof SpeechInterruptedError) || signal.aborted) throw error;
      this.show("确认收音被打断了，重新听一次。请直接说「" + command + "」");
      await delay(500);
      if (signal.aborted) throw error;
      return this.capture();
    }
  },

  async hearInstruction(signal) {
    try {
      return await this.capture();
    } catch (error) {
      if (!(error instanceof NoSpeechError) || signal.aborted) throw error;
      this.show("我还在听，请说话");
      await delay(400);
      if (signal.aborted) throw error;
      return this.capture();
    }
  },

  async listen() {
    if (!this.visible || this.controller || this.data.active) return;
    const controller = new AbortController();
    this.controller = controller;
    this.setData({ active: true });
    this.show((this.label ? this.label + " · " : "") + "请说话");
    try {
      let speech = await this.hearInstruction(controller.signal);
      if (!speech || controller.signal.aborted) return;
      if (this.pending && speech.uncertain && ["确认", "确认保存"].includes(voiceCommand(speech.text))) {
        this.show("刚才的确认不够清楚。要保存请再说一次「确认保存」");
        speech = await this.hearConfirmation(controller.signal, "确认保存");
        if (controller.signal.aborted) return;
        if (voiceCommand(speech.text) === "确认") {
          this.show("未提交确认。保留草稿，叫「乐奇」后可继续");
          return;
        }
      }
      const userText = speech.text;
      if (voiceCommand(userText) === "切换账户") {
        this.beginPairing();
        return;
      }
      this.show("正在处理…");
      let answer = await this.sendToPA(userText, controller.signal, speech.uncertain);
      if (controller.signal.aborted) return;
      let retainDraft = false;
      // A correction is a new instruction, and may itself yield a new card.
      for (let turn = 0; this.pending && turn < 4; turn++) {
        this.show(this.uncertainDraft ? "请核对识别原话，确认无误后说「确认」" : "请说「确认」或「取消」");
        let followup;
        let fallback = "确认已超时。叫「乐奇」后请重新说完整指令。";
        try {
          followup = await this.hearConfirmation(controller.signal, "确认");
          if (controller.signal.aborted) return;
          if (followup.uncertain && ["确认", "确认保存"].includes(voiceCommand(followup.text))) {
            fallback = "没能确认保存。叫「乐奇」后请重新说完整指令。";
            this.show("刚才的确认不够清楚。要保存请再说一次「确认保存」");
            followup = await this.hearConfirmation(controller.signal, "确认保存");
            if (controller.signal.aborted) return;
            if (voiceCommand(followup.text) === "确认") {
              this.clearDraft();
              answer = fallback;
              break;
            }
          }
        } catch (error) {
          if (controller.signal.aborted) return;
          if (error instanceof SpeechInterruptedError) {
            answer = "草稿还在，未提交确认。叫「乐奇」后可继续";
            retainDraft = true;
            break;
          }
          if (!(error instanceof NoSpeechError)) throw error;
          answer = fallback;
          this.clearDraft();
          break;
        }
        if (controller.signal.aborted) return;
        answer = await this.sendToPA(followup.text, controller.signal, followup.uncertain);
      }
      if (controller.signal.aborted) return;
      if (this.pending && !retainDraft) {
        this.clearDraft();
        answer = "改动较多。叫「乐奇」后请重新说完整指令。";
      }
      this.show(answer);
      speak(answer);
    } catch (error) {
      if (!controller.signal.aborted) {
        const message = error instanceof NoSpeechError ? "未收到语音 · 叫「乐奇」重新听" :
          error instanceof SpeechInterruptedError ? "麦克风未就绪 · 叫「乐奇」重试" :
          error.message || "暂时无法连接，请稍后重试";
        this.show(message);
      }
    } finally {
      if (this.controller === controller) {
        this.controller = null;
        this.setData({ active: false, capturing: false });
      }
    }
  },

  async sendToPA(text, signal, uncertain = false, mediaRef, hostedOriginal, previousDecisions = []) {
    if (!this.bearer) {
      const health = await request("/health", signal);
      if (health.status !== "ok") throw new Error("PA 服务暂不可用");
      return "语音和网络已连通。请完成 PA 账户绑定。";
    }
    if (!this.registered) {
      await request("/v1/devices/register", signal, this.bearer, {
        device_id: this.device, capabilities: { text: true, audio: true, camera: true }
      });
      this.registered = true;
    }
    const command = voiceCommand(text);
    if (this.pending && confirmationCommands.includes(command)) {
      if (Date.parse(this.pending.body.expires_at) <= Date.now()) {
        this.clearDraft();
        return "这份草稿已过期，请重新说完整指令。";
      }
      const confirm = command.startsWith("确认");
      const result = await request("/v1/actions", signal, this.bearer, {
        event_id: crypto.randomUUID(),
        payload: {
          action: confirm ? "confirm" : "reject",
          draft_id: this.pending.id,
          revision: this.pending.revision
        }
      });
      if (signal.aborted) return "";
      this.clearDraft();
      if (confirm && result.status === "committed") return "已确认保存。";
      if (!confirm && result.status === "rejected") return "已取消草稿。";
      return "事项状态已变更，请重新查询。";
    }
    if (confirmationCommands.includes(command)) return "当前没有待确认草稿。";
    this.clearDraft();
    const run = await retryRead("/v1/inputs", signal, this.bearer, {
      event_id: crypto.randomUUID(), device_id: this.device, text, media_ref: mediaRef
    });
    const deadline = Date.now() + 80000;
    while (!signal.aborted && Date.now() < deadline) {
      let state;
      try {
        state = await retryRead("/v1/state?voice_run=" + encodeURIComponent(run.run_id), signal, this.bearer);
      } catch (error) {
        if (signal.aborted) return "";
        if (error.status && error.status < 500) throw error;
        await delay(1250);
        continue;
      }
      if (signal.aborted) return "";
      const answer = state.recent_events.find(e => e.run_id === run.run_id && e.type === "output.answer");
      if (answer) {
        const drafts = state.draft.filter(d => (hostedOriginal || d.body.run_id === run.run_id) &&
          d.body.status === "pending");
        this.pending = drafts.length === 1 ? drafts[0] : null;
        const response = (answer.payload.detail || answer.payload.lines.join(" ")).slice(0, hostedOriginal ? 1500 : 120);
        if (hostedOriginal && drafts.length) {
          this.setData({cardActions: true});
          const carried = drafts.some(draft => draft.body.run_id !== run.run_id);
          return this.showDraftDecisions(drafts, hostedOriginal, previousDecisions,
            carried || drafts.length > 1 ? response : "");
        }
        if (this.pending) {
          this.draftCard = "听到 · " + (hostedOriginal || text).replace(/\s+/g, " ") + "\n" + describeDraft(this.pending.body);
          this.uncertainDraft = uncertain;
        }
        if (hostedOriginal) {
          const candidates = (state.memory || []).filter(row => row.body.source_run === run.run_id && row.body.status === "pending");
          if (candidates.length === 1 && drafts.length === 0) {
            this.draftCard = "听到 · " + hostedOriginal + "\n记住 · " + candidates[0].body.text;
            return this.saveVoiceDecision("memory", candidates[0], Date.now() + 90000, {action: "save"});
          }
        }
        if (hostedOriginal) return this.voiceAnswer(run.run_id, response);
        return this.pending ? response + "。要保存，请再说确认。" : response || "没有可显示的回复。";
      }
      await delay(1250);
    }
    throw new Error("助手暂未返回，请稍后再试");
  }
};
</script>

<page>
  <view class="home">
    <text class="brand">PA 1.0.34b</text>
    <text class="confirmation" ink:if="{{panel.code && !reminder}}">待确认 {{panel.code}} · 说「让 PA 确认」加编号</text>
    <scroll-view id="card-viewport" class="viewport" scroll-y="true" scroll-top="{{scrollTop}}">
      <view class="stack" ink:if="{{reminder}}">
        <text class="label">到点提醒 {{reminder.time}}</text>
        <text class="headline">{{reminder.action}}</text>
        <text class="support" ink:if="{{reminder.hasTitle}}">{{reminder.title}}</text>
      </view>
      <view class="stack" ink:elif="{{panel.fields.length}}">
        <view class="field" ink:for="{{panel.fields}}" ink:key="id">
          <text class="label">{{item.label}}</text>
          <text class="value">{{item.value}}</text>
        </view>
        <view class="field" ink:if="{{panel.original}}">
          <text class="label">识别原话</text>
          <text class="support">{{panel.original}}</text>
        </view>
        <text class="support">{{panel.main}}</text>
      </view>
      <view class="stack" ink:else>
        <text class="value">{{panel.main}}</text>
        <text class="support" ink:if="{{panel.next}}">{{panel.next}}</text>
      </view>
    </scroll-view>
  </view>
</page>

<style>
.home { display: flex; flex-direction: column; width: 100%; height: 100%; padding: 10px 16px; gap: 8px; }
.brand { font-size: 12px; font-weight: 600; flex-shrink: 0; }
.viewport { width: 100%; height: 96px; flex-shrink: 0; overflow: hidden; }
.stack { display: flex; flex-direction: column; gap: 9px; padding: 0 0 8px; }
.field { display: flex; flex-direction: column; gap: 2px; }
.confirmation { flex-shrink: 0; font-size: 15px; font-weight: 700; line-height: 19px; }
.label, .support { font-size: 13px; line-height: 17px; }
.label { font-weight: 600; }
.value { font-size: 17px; line-height: 22px; }
.headline { font-size: 23px; line-height: 27px; font-weight: 700; }
</style>
