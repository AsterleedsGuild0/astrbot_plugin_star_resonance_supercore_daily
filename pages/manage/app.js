const bridge = window.AstrBotPluginPage;

const state = {
  settings: {},
};

const el = (id) => document.getElementById(id);

function showToast(message, isError = false) {
  const toast = el("toast");
  toast.textContent = message;
  toast.classList.toggle("error", isError);
  toast.hidden = false;
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => {
    toast.hidden = true;
  }, 4200);
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[char]);
}

function setChip(text, isError = false) {
  const chip = el("status-chip");
  chip.textContent = text;
  chip.classList.toggle("error", isError);
}

function fillSettings(settings) {
  state.settings = settings || {};
  el("reminder-times").value = (settings.reminder_times || []).join(", ");
  el("activity-start").value = settings.activity_start || "";
  el("activity-end").value = settings.activity_end || "";
  el("activity-url").value = settings.activity_url || "";
  el("act-id").value = settings.act_id ?? "";
  el("flow-team-info").value = settings.flow_team_info ?? "";
  el("flow-team-points").value = settings.flow_team_points ?? "";
  el("flow-quota").value = settings.flow_quota ?? "";
}

function renderTeams(teams) {
  const container = el("teams");
  if (!teams || teams.length === 0) {
    container.innerHTML = '<div class="empty">本群还没有登记小队。</div>';
    return;
  }
  container.innerHTML = teams
    .map((team) => {
      const done = new Set(team.today_done || []);
      const members = (team.members || [])
        .map(
          (qq) =>
            `<span class="member ${done.has(qq) ? "done" : ""}">${escapeHtml(qq)}${
              done.has(qq) ? " · 已签" : ""
            }</span>`,
        )
        .join("");
      return `
        <article class="team">
          <div class="team-head">
            <div>
              <div class="team-title">${escapeHtml(team.name || team.team_id)}</div>
              <div class="team-meta">
                群 ${escapeHtml(team.group_id || "-")} · 成行 ${escapeHtml(team.formed_on || "-")} ·
                今日 ${team.points ?? 0} 分
              </div>
            </div>
            <button class="danger" data-team="${escapeHtml(team.team_id)}">删除</button>
          </div>
          <div class="members">${members || '<span class="empty">暂无队员</span>'}</div>
        </article>`;
    })
    .join("");

  container.querySelectorAll("button[data-team]").forEach((button) => {
    button.addEventListener("click", () => deleteTeam(button.dataset.team));
  });
}

async function load() {
  try {
    const data = await bridge.apiGet("panel/state");
    fillSettings(data.settings);
    renderTeams(data.teams);
    setChip(`已开启群 ${data.groups.length} 个`);
  } catch (error) {
    setChip("加载失败", true);
    showToast(error.message || "加载失败", true);
  }
}

async function saveSettings() {
  const times = el("reminder-times")
    .value.split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  const payload = {
    reminder_times: times,
    activity_start: el("activity-start").value.trim(),
    activity_end: el("activity-end").value.trim(),
    activity_url: el("activity-url").value.trim(),
    act_id: Number(el("act-id").value),
    flow_team_info: Number(el("flow-team-info").value),
    flow_team_points: Number(el("flow-team-points").value),
    flow_quota: Number(el("flow-quota").value),
  };
  try {
    const data = await bridge.apiPost("panel/settings", payload);
    fillSettings(data.settings);
    showToast("设置已保存，提醒时刻已重新调度");
  } catch (error) {
    showToast(error.message || "保存失败", true);
  }
}

async function deleteTeam(teamId) {
  try {
    await bridge.apiPost(`panel/teams/${teamId}/delete`, {});
    showToast("小队已删除");
    await load();
  } catch (error) {
    showToast(error.message || "删除失败", true);
  }
}

await bridge.ready();
el("save-settings").addEventListener("click", saveSettings);
await load();
