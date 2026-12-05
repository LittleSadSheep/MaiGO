/** 用网址 hash 记录当前页签：不引入路由库，刷新、后退、前进都停在同一个页面。
 * 未知的页面 id 回到第一个页面。
 */
import { onMounted, ref, watch, type Ref } from "vue";
import { FIRST_PAGE_ID } from "../constants/labels";

export interface UseHashPageReturn {
  /** 当前页面 id（PAGES 里的 id）。 */
  currentPage: Ref<string>;
  /** 切换页面并同步到网址 hash。 */
  goTo: (pageId: string) => void;
}

/** 从 location.hash 里解析页面 id（形如 `#/anchors`），没有或未知时返回第一个页面。 */
function readPageFromHash(): string {
  const raw = window.location.hash.replace(/^#\/?/, "").trim();
  return raw || FIRST_PAGE_ID;
}

export function useHashPage(isValidPage: (pageId: string) => boolean): UseHashPageReturn {
  const currentPage = ref<string>(FIRST_PAGE_ID);

  function applyHash(): void {
    const pageId = readPageFromHash();
    // 未知的页面（手输错 hash、旧链接）回到第一个页面并把 hash 修正过来；
    // 合法的保持现状。首次加载、hash 后退/前进、页内切换都走这一套校验。
    currentPage.value = isValidPage(pageId) ? pageId : FIRST_PAGE_ID;
    const expectedHash = `#/${currentPage.value}`;
    if (window.location.hash !== expectedHash) {
      // 用 replaceState 修正非法或缺失的 hash，不额外产生一条历史记录。
      window.history.replaceState(null, "", expectedHash);
    }
  }

  // 首次加载就校验：空 hash 补写成第一个页面，非法 hash 修正回第一个页面，
  // 合法 hash 原样保留。不在 onMounted 里做，避免首帧渲染在空白页。
  applyHash();

  onMounted(() => {
    window.addEventListener("hashchange", applyHash);
  });

  watch(currentPage, (pageId) => {
    const expectedHash = `#/${pageId}`;
    if (window.location.hash !== expectedHash) {
      window.location.hash = expectedHash;
    }
  });

  function goTo(pageId: string): void {
    if (!isValidPage(pageId)) return;
    currentPage.value = pageId;
  }

  return { currentPage, goTo };
}
