// 지금 보는 원고의 상태를 읽는 함수.
import { app } from "./common.js";

export const NEEDS_OK = new Set(["fix", "already"]);

export const no = (id) => id.replace(/^[a-z]+/, "");
export const requests = () => app.run.opinions.filter((o) => o.is_request);
export const item = (id) => app.run.items[id];
export const result = (id) => app.run.items[id]?.result ?? null;
export const picked = () => (app.run.picked ? result(app.run.picked) : null);
export const working = (id) => ["received", "solving", "reviewing"].includes(app.run.items[id]?.state);
export const needsOk = (id) => !working(id) && NEEDS_OK.has(result(id)?.status);
export const decided = (id) => app.run.approved[id] !== undefined || app.run.skipped[id] !== undefined;
export const undecided = () => requests().filter((o) => needsOk(o.id) && !decided(o.id));
/** 같은 자리를 고치거나 함께 푼 의견. 함께 승인하고 함께 뺀다. */
export function mates(id) {
  const group = app.run.groups.find((g) => g.includes(id)) ?? [id], r = result(id);
  return [...new Set([id, ...group, ...(r?.status === "fix" ? r.tied : [])])];
}
export const leans = (id) => result(id)?.leans ?? [];

/** 이 의견을 승인하면 함께 승인할 의견. 값을 가져다 쓴 의견까지 거슬러 올라간다. */
export function needed(id) {
  const all = new Set([id]);
  for (const i of all) for (const j of [...mates(i), ...leans(i)]) all.add(j); // 도는 동안 더한 것도 이어서 본다
  return [...all];
}

/** 이 의견들의 승인이 풀리면 따라서 풀리는 의견. */
export function resting(ids) {
  const all = new Set(ids);
  for (const i of all) for (const o of requests()) if (leans(o.id).includes(i)) mates(o.id).forEach((m) => all.add(m));
  return [...all].filter((i) => !ids.includes(i) && app.run.approved[i] !== undefined);
}

/** 마지막으로 답을 받은 뒤의 기록만. */
export function activeSteps(id) {
  const all = item(id).steps;
  return all.slice(all.findLastIndex((x) => x.said) + 1);
}
