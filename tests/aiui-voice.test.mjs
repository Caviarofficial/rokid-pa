import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const packageRoot = new URL("../aiui/pa/", import.meta.url);
const ink = fs.readFileSync(new URL("pages/home/index.ink", packageRoot), "utf8");
const pageSource = ink.match(/<script setup>\s*([\s\S]*?)<\/script>/)[1]
  .replace(/^import .*;$/gm, "")
  .replace("export default {", "globalThis.page = {");

function runtime(extra = {}) {
  const context = vm.createContext({
    setTimeout, clearTimeout, AbortController, SpeechSynthesisUtterance: class {},
    speechSynthesis: { speak() {} }, ...extra
  });
  vm.runInContext(pageSource, context);
  context.page.setData = patch => Object.assign(context.page.data, patch);
  return context;
}

function result(transcript, confidence, isFinal) {
  return Object.assign([{ transcript, confidence }], { isFinal });
}

async function waitFor(predicate) {
  const end = Date.now() + 2000;
  while (!predicate()) {
    assert.ok(Date.now() < end, "timed out waiting for the next microphone");
    await new Promise(resolve => setTimeout(resolve, 10));
  }
}

test("reopens the saved account through native storage if web storage is unavailable", () => {
  const ctx = runtime({
    localStorage: {getItem() { throw new Error("storage unavailable"); }},
    wx: {getStorageSync() { return JSON.stringify({token: "daily-session", label: "日常账户", device: "aiui-existing", cursor: 42}); }},
  });
  ctx.page.onLoad({pilotSession: ""});
  assert.equal(ctx.page.bearer, "daily-session");
  assert.equal(ctx.page.device, "aiui-existing");
  assert.equal(ctx.page.cursor, 42);
});

test("retains the pairing result before the first network request on the new account", async () => {
  const saved = new Map();
  const requests = [];
  const ctx = runtime({
    localStorage: {setItem(key, value) { saved.set(key, value); }, removeItem() {}},
    crypto: {randomUUID: () => "00000000-0000-0000-0000-000000000000",
      subtle: {digest: async () => new Uint8Array(32)}},
    TextEncoder, fetch: async url => {
      requests.push(url);
      assert.ok(url.endsWith("/v1/aiui/pair"));
      return {ok: true, json: async () => ({token: "daily-session", label: "日常账户"})};
    },
  });
  const page = ctx.page;
  page.visible = true;
  page.show = () => {};
  page.setData = () => {};
  page.startReminderWatch = () => {
    assert.equal(JSON.parse(saved.get("rokid-pa-aiui-binding")).token, "daily-session");
  };
  await page.beginPairing();
  assert.equal(requests.length, 1);
});

test("ignores a premature 'confirm' before the final negative phrase", async () => {
  const ctx = runtime();
  const recognition = { start() {}, abort() {} };
  const input = ctx.recognize(recognition);
  recognition.onresult({ results: [result("确认", 0.91, false)] });
  recognition.onresult({ results: [result("不要确认", 0.97, true)] });
  recognition.onend();
  assert.equal((await input).text, "不要确认");
});

test("keeps the final transcript even when the speech provider reports low confidence", async () => {
  const ctx = runtime();
  const recognition = { start() {}, abort() {} };
  const input = ctx.recognize(recognition);
  recognition.onresult({ results: [result("确认", 0.35, true)] });
  recognition.onend();
  const speech = await input;
  assert.equal(speech.text, "确认");
  assert.equal(speech.uncertain, true);
});

test("a timed-out card clears and the next wake takes a fresh instruction", async () => {
  const ctx = runtime();
  const page = ctx.page;
  const Timeout = vm.runInContext("NoSpeechError", ctx);
  const samples = ["提醒我喝水", new Timeout(), "提醒我拿书", "确认"];
  const requests = [];
  const displayed = [];
  page.visible = true;
  page.capture = async () => {
    const value = samples.shift();
    if (typeof value !== "string") throw value;
    return {text: value, uncertain: false};
  };
  page.show = message => displayed.push(message);
  page.setData = patch => Object.assign(page.data, patch);
  page.sendToPA = async text => {
    requests.push([text, page.pending?.id]);
    if (text === "确认") {
      page.clearDraft();
      return "已确认保存。";
    }
    page.pending = { id: text };
    return "拟好草稿";
  };
  await page.listen();
  assert.equal(page.pending, null);
  assert.match(displayed.at(-1), /确认已超时/);
  await page.listen();
  assert.deepEqual(requests, [
    ["提醒我喝水", undefined], ["提醒我拿书", undefined], ["确认", "提醒我拿书"]
  ]);
});

test("shows a low-confidence draft and requires explicit confirmation twice when needed", async () => {
  const ctx = runtime();
  const page = ctx.page;
  const samples = ["明天下午拿伞", "确认", "确认保存"];
  const requests = [];
  const displayed = [];
  page.visible = true;
  page.capture = async () => ({text: samples.shift(), uncertain: true});
  page.show = text => displayed.push(text);
  page.setData = patch => Object.assign(page.data, patch);
  page.sendToPA = async (text, _signal, uncertain) => {
    requests.push([text, uncertain]);
    if (text === "确认保存") {
      page.clearDraft();
      return "已确认保存。";
    }
    page.pending = {id: "new-draft"};
    page.uncertainDraft = uncertain;
    return "拟好草稿";
  };
  await page.listen();
  assert.deepEqual(requests, [["明天下午拿伞", true], ["确认保存", true]]);
  assert.ok(displayed.some(text => /核对识别原话/.test(text)));
  assert.ok(displayed.some(text => /再说一次/.test(text)));
});

test("confirmation capture retries a microphone interruption in the same page", async () => {
  const ctx = runtime();
  const page = ctx.page;
  const Interrupted = vm.runInContext("SpeechInterruptedError", ctx);
  const displayed = [];
  const samples = [new Interrupted(), {text: "确认", uncertain: false}];
  page.show = text => displayed.push(text);
  page.capture = async () => {
    const sample = samples.shift();
    if (typeof sample.text !== "string") throw sample;
    return sample;
  };
  const result = await page.hearConfirmation(new AbortController().signal, "确认");
  assert.equal(result.text, "确认");
  assert.match(displayed[0], /重新听一次/);
  assert.equal(samples.length, 0);
});

test("the manual control can retire a stalled microphone before allowing a new one", async () => {
  const microphones = [];
  const ctx = runtime({ SpeechRecognition: class {
    start() { microphones.push(this); }
    abort() { this.aborted = true; }
  } });
  const page = ctx.page;
  page.visible = true;
  page.bearer = "test";
  page.label = "日常账户";
  page.setData = patch => Object.assign(page.data, patch);
  const requests = [];
  page.sendToPA = async text => { requests.push(text); return "收到"; };
  const first = page.listen();
  assert.match(page.data.display, /请说话/);
  await waitFor(() => microphones.length === 1);
  await page.restartListening();
  await first;
  assert.equal(microphones[0].aborted, true);
  assert.equal(microphones.length, 1);
  assert.match(page.data.display, /已结束上一轮收音/);
  microphones[0].onresult({ results: [result("过期指令", 0.99, true)] });
  const second = page.restartListening();
  await waitFor(() => microphones.length === 2);
  assert.equal(microphones.length, 2);
  assert.equal(page.data.display, "日常账户 · 请说话");
  microphones[1].onresult({ results: [result("本轮指令", 0.98, true)] });
  microphones[1].onend();
  await second;
  assert.deepEqual(requests, ["本轮指令"]);
  assert.equal(page.data.active, false);
});

test("page hide clears the opening state even if native abort throws", async () => {
  let microphone;
  const ctx = runtime({ SpeechRecognition: class {
    start() { microphone = this; }
    abort() { throw new Error("native session already ended"); }
  } });
  const page = ctx.page;
  page.visible = true;
  page.bearer = "test";
  page.setData = patch => Object.assign(page.data, patch);
  page.startReminderWatch = () => {};
  const opening = page.listen();
  assert.ok(microphone);
  page.onHide();
  assert.match(page.data.display, /已暂停/);
  assert.equal(page.controller, null);
  assert.equal(page.data.active, false);
  await opening;
  page.onShow();
  assert.match(page.data.display, /说「乐奇，让PA/);
});

test("a hosted voice request uses the bound account and never opens the page microphone", async () => {
  const changes = [];
  const storage = new Map();
  const responses = {
    "/v1/devices/register": {},
    "/v1/inputs": {run_id: "run"},
    "/v1/state": {
      recent_events: [{run_id: "run", type: "output.answer", payload: {lines: ["草稿已生成"]}}],
      draft: [{id: "draft", revision: 1, body: {
        run_id: "run", title: "喝水", operation: "create", status: "pending",
        expires_at: new Date(Date.now() + 90000).toISOString(), due_at: "2026-12-20T16:00:00+08:00"
      }}]
    },
    "/v1/actions": {status: "committed"}
  };
  const ctx = runtime({
    localStorage: {
      getItem(key) { return storage.get(key) || (key === "rokid-pa-aiui-binding" ?
        JSON.stringify({token: "saved-account", device: "aiui-test"}) : null); },
      setItem(key, value) { storage.set(key, value); },
      removeItem(key) { storage.delete(key); }
    },
    crypto,
    SpeechRecognition: class {constructor() { assert.fail("hosted input opened the page microphone"); }},
    async fetch(url, options) {
      const path = new URL(url).pathname.replace("/rokid-pa", "");
      assert.equal(options.headers.Authorization, "Bearer saved-account");
      changes.push([path, options.body && JSON.parse(options.body)]);
      return {ok: true, json: async () => responses[path]};
    }
  });
  const page = ctx.page;
  page.setData = (patch, callback) => {
    assert.equal(callback, undefined);
    Object.assign(page.data, patch);
  };
  page.querySelector = () => { throw new Error("Scroll entity unavailable"); };
  page.startReminderWatch = () => {};
  page.onLoad({utterance: "两分钟后提醒我喝水", pilotSession: "external"});
  page.onShow();
  await waitFor(() => !page.data.active);
  assert.match(page.data.display, /喝水/);
  assert.equal(page.data.cardActions, true);
  const confirmation = ink.indexOf('待确认 {{panel.code}}');
  assert.ok(confirmation > 0 && confirmation < ink.indexOf("<scroll-view"));
  page.onShow();
  await page.runCardAction("确认");
  assert.equal(changes.filter(([path]) => path === "/v1/inputs").length, 1);
  assert.equal(changes.filter(([path]) => path === "/v1/actions").length, 0);
  const code = page.loadVoiceDecision().code;
  await page.runCardAction("确认P123");
  assert.match(page.data.message, /逐位重报四位编号/);
  assert.equal(page.loadVoiceDecision().code, code);
  assert.equal(changes.filter(([path]) => path === "/v1/inputs").length, 1);
  assert.equal(page.data.panel.code, code);
  const wrong = code === "0000" ? "0001" : "0000";
  await page.runCardAction("确认" + wrong);
  assert.equal(changes.filter(([path]) => path === "/v1/actions").length, 0);
  await page.runCardAction("问P，a四位编号是多少？");
  assert.equal(page.loadVoiceDecision().code, code);
  assert.match(page.data.message, /^确认编号：[零一二三四五六七八九](?:、[零一二三四五六七八九]){3}。/);
  assert.equal(changes.filter(([path]) => path === "/v1/inputs").length, 1);
  // A second Rokid wake can open a fresh page. Only the referenced card is accepted.
  page.onHide();
  page.onLoad({utterance: "向PA确认" + code + "。"});
  page.onShow();
  await waitFor(() => !page.data.active);
  const decisions = changes.filter(([path]) => path === "/v1/actions");
  assert.equal(decisions.length, 1);
  assert.deepEqual(decisions[0][1].payload, {action: "confirm", draft_id: "draft", revision: 1});
  assert.equal(page.data.display, "已确认保存。");
  await page.runCardAction("确认" + code);
  assert.equal(changes.filter(([path]) => path === "/v1/actions").length, 1);
});

test("cancelled, quoted, and existing photo requests never open a camera", async () => {
  const ctx = runtime({fetch: () => assert.fail("unexpected capture request")});
  const requests = [];
  ctx.page.sendToPA = async (text, _signal, _uncertain, ref) => { requests.push({text, ref}); return "回答"; };
  const {signal} = new AbortController();
  await ctx.page.handleHostedVoice("乐奇，问问PA不要拍照，讲讲今天的天气", signal);
  await ctx.page.handleHostedVoice("乐奇，让PA别做目检", signal);
  await ctx.page.handleHostedVoice("目检是做目视检查吗？", signal);
  await ctx.page.handleHostedVoice("乐奇，问问 PA，提醒我明天看包装", signal);
  await ctx.page.handleHostedVoice("乐奇，问问 PA，读标签是什么意思", signal);
  assert.match(await ctx.page.handleHostedVoice("乐奇，让PA识别刚才那张照片", signal), /本轮|这轮没有收到/);
  assert.equal(requests.length, 5);
  assert.ok(requests.every(entry => entry.ref === undefined));
});

test("spoken confirmation preserves leading zeros and never matches a negative phrase", () => {
  const ctx = runtime();
  assert.equal(ctx.spokenDecision("乐奇，让 PA 确认编号零幺二三").code, "0123");
  assert.equal(ctx.spokenDecision("乐奇，让 PA 不要确认零幺二三"), null);
  assert.equal(ctx.spokenDecision("乐奇，让 PA 确认零幺二三，不对取消"), null);
  assert.equal(ctx.spokenDecision("让 P A 确认编号 0123 的草稿").code, "0123");
  assert.equal(ctx.spokenDecision("确认编号 0123？"), null);
});

test("eye can continue a long answer after a transient timeout without repeating the model turn", async () => {
  const storage = new Map();
  const content = "北京明天早晨气温较低，".repeat(5) + "下午转晴，出门留意风力变化。";
  let calls = 0;
  const ctx = runtime({
    localStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)},
    async fetch(url) {
      assert.match(url, /voice_run=weather-run$/);
      if (++calls === 1) throw new Error("request timeout");
      return {ok: true, json: async () => ({recent_events: [{run_id: "weather-run",
        payload: {status: "completed", detail: content}}]})};
    }
  });
  const page = ctx.page;
  page.device = "same-eye";
  assert.match(page.voiceAnswer("weather-run", content), /继续读/);
  const rest = await page.resumeAnswer("继续读", new AbortController().signal);
  assert.match(rest, /出门留意风力变化/);
  assert.equal(calls, 2);
});

test("final text survives a missing end event and the old microphone is released", async () => {
  const timers = new Map();
  let aborted = false;
  const ctx = runtime({
    setTimeout(callback, ms) { timers.set(ms, callback); return ms; },
    clearTimeout(ms) { timers.delete(ms); }
  });
  const mic = {start() {}, abort() { aborted = true; }};
  const input = ctx.recognize(mic);
  mic.onresult({results: [result("两分钟后提醒我喝水", 0.98, true)]});
  timers.get(650)();
  assert.equal(aborted, true);
  assert.equal((await input).text, "两分钟后提醒我喝水");
});

test("only overflowing card content scrolls, pauses at both ends, and stops after hide", () => {
  let now = 0;
  let sequence = 0;
  const timers = new Map();
  function advance(to) {
    for (;;) {
      const next = [...timers].sort(([, a], [, b]) => a.at - b.at)[0];
      if (!next || next[1].at > to) break;
      const [id, task] = next;
      now = task.at;
      timers.delete(id);
      task.run();
    }
    now = to;
  }

  const ctx = runtime({
    Date: {now: () => now},
    setTimeout(run, delay) {
      timers.set(++sequence, {at: now + delay, run});
      return sequence;
    },
    clearTimeout(id) {
      assert.ok(Number.isInteger(id));
      timers.delete(id);
    }
  });
  const page = ctx.page;
  const viewport = {scrollHeight: 80, clientHeight: 80, scrollTop: 0};
  page.visible = true;
  page.querySelector = selector => {
    assert.equal(selector, "#card-viewport");
    return viewport;
  };
  page.setData = (patch, applied) => {
    Object.assign(page.data, patch);
    applied?.();
  };
  page.show("短内容", undefined, true);
  advance(2100);
  assert.equal(page.data.scrollTop, 0);
  assert.equal(timers.size, 0);

  viewport.scrollHeight = 100;
  page.show("语音只读当前段", "窗口显示完整正文", true);
  assert.equal(page.data.panel.main, "窗口显示完整正文");
  advance(4099);
  assert.equal(page.data.scrollTop, 0);
  advance(4150);
  assert.equal(page.data.scrollTop, 1);
  advance(5100);
  assert.equal(page.data.scrollTop, 20);
  advance(8099);
  assert.equal(page.data.scrollTop, 20);
  advance(8150);
  assert.equal(page.data.scrollTop, 19);
  advance(9100);
  assert.equal(page.data.scrollTop, 0);
  advance(11099);
  assert.equal(page.data.scrollTop, 0);
  advance(11150);
  assert.equal(page.data.scrollTop, 1);

  page.show("换一条", undefined, true);
  advance(11150);
  assert.equal(page.data.scrollTop, 0);
  advance(13149);
  assert.equal(page.data.scrollTop, 0);
  page.onHide();
  advance(18000);
  assert.equal(timers.size, 0);
  assert.equal(page.data.scrollTop, 0);
});

test("a fresh voice card restores a confirmation code from the authenticated window context", async () => {
  const device = "aiui-window-test";
  const decision = {device, code: "0808", event: "same-event", id: "draft-id", type: "draft",
    revision: 1, expires: Date.now() + 60000};
  let stored = decision;
  let committed = 0;
  const ctx = runtime({
    localStorage: {getItem() { throw Error("disabled"); }, setItem() { throw Error("disabled"); }},
    fetch: async (url, options) => {
      const path = new URL(url).pathname;
      if (path.endsWith("/window-context")) {
        if (options.method === "GET") return {ok: true, json: async () => ({decision: stored, reply: null, revision: 1})};
        stored = JSON.parse(options.body).decision;
        return {ok: true, json: async () => ({status: "saved"})};
      }
      assert.ok(path.endsWith("/actions"));
      assert.equal(JSON.parse(options.body).payload.draft_id, "draft-id");
      committed++;
      return {ok: true, json: async () => ({status: "committed"})};
    }
  });
  Object.assign(ctx.page, {visible: true, bearer: "daily", device, windowSession: true});
  await ctx.page.runCardAction("让 PA 确认零八零八");
  await ctx.page.runCardAction("让 PA 确认零八零八");
  assert.equal(committed, 1);
  assert.equal(ctx.page.data.message, "已确认保存。");
});

test("two hosted drafts stay separately confirmable, even when their initial code collides", async () => {
  const writes = [];
  let events = 0;
  const expires_at = new Date(Date.now() + 60000).toISOString();
  const rows = [
    {id: "reminder", revision: 1, body: {title: "买牛奶", operation: "create", status: "pending", expires_at}},
    {id: "list", revision: 1, body: {title: "购物清单", operation: "note", status: "pending", expires_at}},
  ];
  const {page} = runtime({
    crypto: {getRandomValues: numbers => {numbers[0] = 123;}, randomUUID: () => String(++events)},
    fetch: async (url, options) => {
      if (url.endsWith("/v1/state")) return {ok: true, json: async () => ({draft: rows})};
      assert.ok(url.endsWith("/v1/actions"));
      writes.push(JSON.parse(options.body));
      return {ok: true, json: async () => ({status: "committed"})};
    }
  });
  Object.assign(page, {bearer: "daily", device: "aiui-test", windowContext: {decision: null}});
  page.showDraftDecisions(rows, "提醒并建清单", [], "");
  assert.match(page.draftCard, /买牛奶（0123）/);
  assert.match(page.draftCard, /购物清单（0124）/);
  const signal = new AbortController().signal;
  assert.match(await page.handleHostedVoice("确认0124", signal), /已确认保存。剩余编号：零、一、二、三/);
  const echo = JSON.stringify({description: "只填用户本轮实际说的话", type: "string"});
  assert.match(await page.handleHostedVoice(echo, signal), /草稿还在。确认编号：零、一、二、三/);
  assert.match(await page.handleHostedVoice("确认0124", signal), /已确认保存。剩余编号/);
  assert.equal(page.loadVoiceDecision().code, "0123");
  assert.equal(await page.handleHostedVoice("确认0123", signal), "已确认保存。");
  assert.deepEqual(writes.map(write => write.payload.draft_id), ["list", "reminder"]);
});

test("window inspection requests one phone capture and recognizes only its returned frame", async () => {
  const id = "00000000-0000-0000-0000-000000000001";
  const requests = [];
  const ctx = runtime({crypto: {randomUUID: () => id}, setTimeout: callback => callback(),
    async fetch(url, options) {
      requests.push(options.method);
      if (options.method === "POST") {
        assert.match(url, /\/v1\/aiui\/inspection$/);
        assert.deepEqual(JSON.parse(options.body), {request_id: id});
        return {ok: true, json: async () => ({status: "queued"})};
      }
      assert.ok(url.endsWith("/inspection/" + id));
      return {ok: true, json: async () => ({status: "ready", media_ref: "first-frame"})};
    }});
  let question;
  ctx.page.sendToPA = async (text, _signal, _uncertain, media) => {
    assert.equal(ctx.page.data.message, "取帧成功，正在识别…");
    assert.match(text, /^请根据当前图片回答。/);
    assert.doesNotMatch(text, /眼镜照片/);
    question = text;
    return media;
  };
  for (const utterance of ["a做目检。", "乐奇，问问 PA，开始目检", "乐奇，让 PA 做目检",
    "乐奇，让 PA 识别眼前的物品", "乐奇，让 PA 识别一下我面前的物品",
    "乐奇，让 PA 拍张照，告诉我标签写了什么"]) {
    requests.length = 0;
    assert.equal(await ctx.page.handleHostedVoice(utterance, new AbortController().signal), "first-frame");
    assert.deepEqual(requests, ["POST", "GET"]);
  }
  for (const instruction of ["我眼前的东西是什么", "看一下这个包装"]) {
    requests.length = 0;
    const utterance = "乐奇，问问 PA，" + instruction;
    assert.equal(await ctx.page.handleHostedVoice(utterance, new AbortController().signal), "first-frame");
    assert.equal(question, "请根据当前图片回答。" + instruction);
    assert.deepEqual(requests, ["POST", "GET"]);
  }
  for (const instruction of ["读一下标签", "读一下眼前的字", "这个包装上面写的是什么", "标签写的是什么"]) {
    requests.length = 0;
    const utterance = "乐奇，问问 PA，" + instruction;
    assert.equal(await ctx.page.handleHostedVoice(utterance, new AbortController().signal), "first-frame");
    assert.match(question, /只转录当前照片里能辨认的目标文字/);
    assert.ok(question.endsWith("\n用户问题：" + instruction));
    assert.deepEqual(requests, ["POST", "GET"]);
  }
});

test("a dark phone frame never starts inference or a second capture", async () => {
  let requests = 0;
  const ctx = runtime({crypto: {randomUUID: () => "00000000-0000-0000-0000-000000000001"},
    fetch: async () => {
      requests++;
      return {ok: true, json: async () => ({status: "failed", reason: "dark_camera_frame"})};
    }});
  ctx.page.sendToPA = () => assert.fail("dark frame should not be interpreted");
  assert.match(await ctx.page.handleHostedVoice("乐奇，让 PA 做目检", new AbortController().signal), /首张照片是黑画面/);
  assert.equal(requests, 1);
});

test("poster and calendar questions capture once and request a read-only comparison", async () => {
  let captures = 0;
  const ctx = runtime({crypto: {randomUUID: () => "00000000-0000-0000-0000-000000000001"},
    fetch: async (url, options) => {
      assert.match(url, /\/v1\/aiui\/inspection$/);
      assert.equal(options.method, "POST");
      captures++;
      return {ok: true, json: async () => ({status: "ready", media_ref: "poster-frame"})};
    }});
  ctx.page.sendToPA = async (question, _signal, _uncertain, frame) => {
    assert.equal(ctx.page.data.message, "取帧成功，正在识别…");
    assert.equal(frame, "poster-frame");
    assert.match(question, /^请根据当前图片核对我的日程。/);
    assert.match(question, /下午能去吗/);
    return "calendar-result";
  };
  for (const request of ["前面这个海报上面的会议我下午能去吗", "核对海报日程，我下午能去吗"]) {
    assert.equal(await ctx.page.handleHostedVoice("乐奇，问问 PA，" + request, new AbortController().signal),
      "calendar-result");
  }
  assert.equal(captures, 2);
});

test("a lost inspection response and photo status retry reuse the same request", async () => {
  const id = "00000000-0000-0000-0000-000000000001";
  const cameraJobs = new Set();
  let posts = 0, reads = 0, answers = 0;
  const ctx = runtime({crypto: {randomUUID: () => id}, setTimeout: callback => callback(),
    async fetch(url, options) {
      if (options.method === "POST") {
        cameraJobs.add(JSON.parse(options.body).request_id);
        if (++posts === 1) throw new Error("connection ended after sending request");
        return {ok: true, json: async () => ({status: "capturing"})};
      }
      assert.ok(url.endsWith("/inspection/" + id));
      if (++reads === 1) throw new Error("status connection dropped");
      return {ok: true, json: async () => ({status: "ready", media_ref: "same-frame"})};
    }});
  ctx.page.sendToPA = async (_text, _signal, _uncertain, ref) => { answers++; return ref; };
  assert.equal(await ctx.page.handleHostedVoice("乐奇，让 PA 做目检", new AbortController().signal), "same-frame");
  assert.deepEqual([...cameraJobs], [id]);
  assert.equal(posts, 2);
  assert.equal(reads, 2);
  assert.equal(answers, 1);
});
