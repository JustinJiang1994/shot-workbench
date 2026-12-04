const el = id => document.getElementById(id);
const video = el("video"), audio = el("audio"), seek = el("seek");
let state, sceneId = 1, previewId, captions = [], busy = false, saving = false, exportKey = "", afterKey = null;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (className) element.className = className;
  return element;
}
function button(text, action) {
  const element = node("button", text);
  element.type = "button";
  element.addEventListener("click", action);
  return element;
}
function scene() { return state.scenes.find(item => item.id === sceneId); }
function candidate() { return scene().candidates.find(item => item.id === previewId); }
function time(value) {
  return `00:${value.toFixed(1).padStart(4,"0")}`;
}
function notify(message, error = false) {
  el("feedback").textContent = message;
  el("feedback").classList.toggle("error", error);
}
async function refresh() {
  const response = await fetch("/api/state", {cache:"no-store"});
  if (!response.ok) throw Error("无法读取工作台");
  const next = await response.json();
  if (JSON.stringify(state) === JSON.stringify(next)) return;
  state = next;
  draw();
}
async function post(route, values, message, errorTarget) {
  try {
    const response = await fetch(route, {method:"POST",
      headers:{"Content-Type":"application/json", "X-Storyboard-Token":state.token},
      body: JSON.stringify(values)});
    const result = await response.json();
    if (!response.ok) throw Error(result.error);
    await refresh();
    if (message) notify(message);
    return true;
  } catch (error) {
    if (errorTarget) errorTarget.textContent = error.message;
    else notify(error.message, true);
    return false;
  }
}
function selected(shot) { return shot.candidates.find(item => item.id === shot.selected); }
function label(item) {
  return item.id.length > 10 ? `${item.model} · 重抽 ${item.id.slice(0,4)}` : item.model;
}
async function adopt(id, item) {
  if (saving) return;
  saving = true;
  draw();
  const saved = await post("/api/save", {scene:id, selected:item}, "已替换此片段的导出镜头");
  saving = false;
  if (saved && id === sceneId && previewId !== item) load(item);
  draw();
}
function assemblyKey() { return JSON.stringify(state.scenes.map(s => s.selected)); }
function select(id) {
  sceneId = id;
  el("prompt").value = scene().prompt;
  el("note").value = scene().note;
  load(scene().selected);
  draw();
}
function load(id) {
  video.pause(); audio.pause();
  previewId = id;
  seek.value = 0;
  seek.max = scene().duration;
  const item = candidate();
  video.poster = `/media/${item.id}.jpg`;
  video.src = `/media/${item.id}.mp4`;
  display(0);
}
function display(position) {
  seek.value = position;
  el("elapsed").value = `${position.toFixed(1)} 秒`;
  const t = scene().start + position;
  el("caption").textContent = captions.find(c => t >= c.start && t < c.end)?.text || "";
}
function draw() {
  const current = scene();
  el("project-title").textContent = state.title;
  const length = state.scenes.reduce((sum, item) => sum + item.duration, 0);
  el("project-meta").replaceChildren(
    node("li", `${length.toFixed(1)} 秒`),
    node("li", state.size.replace("x", " × ")),
    node("li", state.has_subtitles ? "原声与字幕" : "原声")
  );
  const mix = state.scenes.map(s => selected(s));
  const counts = new Map();
  for (const item of mix) counts.set(item.model, (counts.get(item.model) ?? 0) + 1);
  el("mix-summary").textContent = [...counts].map(([model,count]) => `${model} ${count} 段`).join(" · ");
  el("timeline").replaceChildren(...state.scenes.map(s => {
    const panel = node("div", null, "timeline-panel");
    panel.classList.toggle("current", s.id === sceneId);
    const tab = button("", () => select(s.id));
    tab.className = "timeline-item";
    tab.setAttribute("aria-current", String(s.id === sceneId));
    tab.append(node("strong",s.title), node("span",`${time(s.start)} – ${time(s.start+s.duration)}`,"timeline-time"));
    const item = selected(s);
    const image = node("img", null, "timeline-thumb");
    image.src = `/media/${item.id}.jpg`;
    image.alt = "";
    const info = node("span", null, "timeline-info");
    info.append(...tab.childNodes, node("span", label(item), "timeline-selected"));
    tab.append(image, info);
    panel.append(tab);
    return panel;
  }));
  el("title").textContent = current.title;
  el("time").textContent = `${time(current.start)} – ${time(current.start+current.duration)}`;
  el("line").textContent = current.line;
  el("count").textContent = `${current.candidates.length} 个版本`;
  el("seconds").textContent = `1080P · ${current.seconds} 秒`;
  el("candidates").replaceChildren(...current.candidates.map(item => {
    const card = node("article", null, item.id === previewId ? "card active" : "card");
    const thumbnail = button("", () => {
      load(item.id);
      draw();
      el("play").click();
    });
    thumbnail.className = "thumb";
    thumbnail.setAttribute("aria-label",`预览 ${item.model} ${item.id.length > 10 ? "重抽版" : "原候选"}`);
    const image = node("img");
    image.src = `/media/${item.id}.jpg`;
    image.alt = "";
    const play = node("span", "▶", "preview-icon");
    play.setAttribute("aria-hidden", "true");
    thumbnail.append(image, play);
    const foot = node("div", null, "card-foot");
    foot.append(node("span", label(item), "candidate-name"));
    const adopted = item.id === current.selected;
    card.classList.toggle("adopted", adopted);
    if (adopted) thumbnail.append(node("span", "已选用", "selected-badge"));
    const use = button(adopted ? "已用于此片段" : "用这个镜头", () => adopt(current.id,item.id));
    use.className = "use-shot";
    use.disabled = adopted || saving;
    foot.append(use);
    card.append(thumbnail,foot);
    if (item.id === previewId && item.prompt !== current.prompt) {
      foot.append(button("用此提示词", () => { el("prompt").value = item.prompt; }));
    }
    return card;
  }));
  const status = {running:"处理中", submitting:"提交中", done:"完成", failed:"失败", paused:"待续查", uncertain:"提交待核对"};
  const sceneActive = state.jobs.some(j => j.kind === "generation" && j.scene === sceneId && ["running","submitting","paused","uncertain"].includes(j.status));
  el("reroll").disabled = sceneActive || busy;
  el("export").disabled = saving || state.jobs.some(j => j.kind === "render" && j.status === "running");
  el("jobs").replaceChildren(...(state.jobs.length ? state.jobs.slice(0,12).map(j => {
    const title = j.kind === "render" ? "混剪导出" : `${state.scenes.find(s=>s.id===j.scene)?.title} · ${j.model==="wan"?"万相 3.0":"HappyHorse 1.1"}`;
    const row = node("div",null,"record");
    row.append(node("span",`${title} · ${status[j.status]}${j.error ? " · "+j.error : ""}`));
    if(j.status === "paused" && j.remote) row.append(button("继续查询",()=>withKey(()=>post("/api/resume",{id:j.id}))));
    return row;
  }) : [node("p","暂无任务")]));
  el("exports").replaceChildren(...(state.exports.length ? state.exports.map(name => {
    const link = node("a",name,"record");
    link.href = `/exports/${encodeURIComponent(name)}`;
    link.download = name;
    return link;
  }) : [node("p","暂无导出")]));
}
video.addEventListener("loadedmetadata", () => { if (previewId) video.currentTime = candidate().start; });
video.addEventListener("play", () => {
  el("play").textContent = "暂停";
  el("play").setAttribute("aria-pressed", "true");
  if (el("sound").checked) {
    audio.currentTime = scene().start + Math.max(0,video.currentTime-candidate().start);
    audio.play().catch(() => notify("浏览器未能播放原声",true));
  }
});
video.addEventListener("pause", () => {
  audio.pause();
  el("play").textContent = "播放";
  el("play").setAttribute("aria-pressed", "false");
});
video.addEventListener("click", () => el("play").click());
video.addEventListener("waiting", () => audio.pause());
video.addEventListener("playing", () => {
  if (el("sound").checked && audio.paused) {
    audio.currentTime = scene().start + Math.max(0,video.currentTime-candidate().start);
    audio.play().catch(() => {});
  }
});
video.addEventListener("timeupdate", () => {
  if (!previewId) return;
  const position = Math.max(0,video.currentTime-candidate().start);
  if (position >= scene().duration) video.pause();
  else if(!audio.paused && Math.abs(audio.currentTime-scene().start-position)>0.25) audio.currentTime=scene().start+position;
  display(Math.min(position,scene().duration));
});
el("play").addEventListener("click", () => {
  if (!previewId) return;
  if (!video.paused) return video.pause();
  if (+seek.value >= scene().duration - .04) video.currentTime = candidate().start;
  video.play().catch(e => notify(e.message,true));
});
seek.addEventListener("input", () => {
  if (!previewId) return;
  const position = +seek.value;
  video.currentTime = candidate().start + position;
  if (el("sound").checked) audio.currentTime = scene().start + position;
  display(position);
});
el("sound").addEventListener("change", () => {
  if (!el("sound").checked) audio.pause();
  else if (!video.paused) {audio.currentTime=scene().start + +seek.value; audio.play().catch(()=>{});}
});
el("save-note").addEventListener("click", () => post("/api/save",{scene:sceneId,note:el("note").value},"备注已保存"));
el("export").addEventListener("click", async () => {
  try {
    await refresh();
    exportKey = assemblyKey();
    el("export-list").replaceChildren(...state.scenes.map(s => {
      const row = node("li");
      row.append(node("span", s.title), node("strong", label(selected(s))));
      return row;
    }));
    const dialog = el("export-dialog");
    dialog.returnValue = "";
    dialog.showModal();
  } catch (error) { notify(error.message,true); }
});
el("export-dialog").addEventListener("close", async () => {
  if (el("export-dialog").returnValue !== "submit") return;
  try {
    await refresh();
    if (assemblyKey() !== exportKey) return notify("分镜选用已更新，请重新确认组合",true);
    await post("/api/render",{},"正在按这组分镜导出，完成后出现在下方");
  } catch (error) { notify(error.message,true); }
});
function showKeyDialog(next = null) {
  afterKey = next;
  el("key-error").textContent = "";
  el("key-input").value = "";
  el("key-dialog").showModal();
}
function withKey(next) {
  if (state.key_ready) next();
  else showKeyDialog(next);
}
el("key-settings").addEventListener("click", () => showKeyDialog());
el("cancel-key").addEventListener("click", () => el("key-dialog").close());
el("key-dialog").addEventListener("close", () => {
  el("key-input").value = "";
  afterKey = null;
});
el("key-form").addEventListener("submit", async event => {
  event.preventDefault();
  el("save-key").disabled = true;
  el("key-error").textContent = "";
  const ok = await post("/api/key", {key:el("key-input").value.trim()}, "百炼 Key 已保存到本次运行", el("key-error"));
  el("save-key").disabled = false;
  if (!ok || !el("key-dialog").open) return;
  const next = afterKey;
  afterKey = null;
  el("key-dialog").close();
  if (next) next();
});
el("generator").addEventListener("submit", event => {
  event.preventDefault();
  withKey(confirmGeneration);
});
function confirmGeneration() {
  el("confirmation").textContent = `将为「${scene().title}」生成 ${scene().seconds} 秒 1080P 镜头，使用 ${el("model").selectedOptions[0].textContent} 并按百炼计费。`;
  const dialog = el("confirm");
  dialog.returnValue = "";
  dialog.showModal();
}
el("confirm").addEventListener("close", async () => {
  if (el("confirm").returnValue !== "submit") return;
  busy = true;
  draw();
  await post("/api/generate",{scene:sceneId,model:el("model").value,prompt:el("prompt").value},"已提交重抽");
  busy = false;
  draw();
});
function parseTime(value) {
  const [hours,minutes,seconds] = value.trim().replace(",",".").split(":").map(Number);
  return hours*3600 + minutes*60 + seconds;
}
try {
  await refresh();
  select(state.scenes[0].id);
  const srt = await (await fetch("/media/subtitle.srt")).text();
  captions = srt.trim().split(/\r?\n\s*\r?\n/).map(block => {
    const [, times, ...lines] = block.split(/\r?\n/);
    const [start,end] = times.split("-->").map(parseTime);
    return {start,end,text:lines.join("\n")};
  });
  display(0);
  setInterval(()=>refresh().catch(()=>{}),5000);
} catch(error) { notify(error.message,true); }
