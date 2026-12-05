/** “言行”页私有：记录上次打开本页的时刻，用来近似“新记下”的判定。
 * 后端的观点与约定没有“运营核对过”这样的字段，所以新与不新只记在浏览器本地：
 * 换一台电脑或清了浏览器数据，所有条目都会重新算作“新记下”。
 */

const STORAGE_KEY = "maigo_anchors_last_visited_ms";

/** 读上次打开本页的时刻（毫秒时间戳）；从没打开过时返回 0（所有条目都算新）。 */
export function readLastVisitedMs(): number {
  const raw = window.localStorage.getItem(STORAGE_KEY);
  if (!raw) return 0;
  const value = Number(raw);
  return Number.isFinite(value) ? value : 0;
}

/** 把“本次打开”的时刻写回本地，下次打开时它就是新的分界线。 */
export function writeLastVisitedMs(ts: number): void {
  window.localStorage.setItem(STORAGE_KEY, String(ts));
}
