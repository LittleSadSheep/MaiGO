/** “今天”页各子组件共享的数据形状：由 TimelineView 从时间线与分支列表响应组装后传下去。 */
import type { CheckoutSession, ExperienceEvent } from "../../api/types";

/** 时间图上一个“按场次运行的时段”色块（已裁剪进当前查看窗口）。 */
export interface LaneSessionBlock {
  checkoutId: string;
  /** 场次标题，悬停时显示。 */
  title: string;
  leftPct: number;
  widthPct: number;
  /** 正在运行的场次：画到“现在”，红色描边。 */
  running: boolean;
  startMs: number;
  endMs: number;
}

/** 时间图上的一行（一个端）。 */
export interface LaneInfo {
  branchId: string;
  /** 端的中文名（来自后端登记表；“手动”行兜底叫“手动”）。 */
  name: string;
  /** 运行方式小字（常驻/按场次）；没有在线状态信息时为空串，不显示。 */
  modeLabel: string;
  /** 是否有在线状态信息（没有就不画状态点）。 */
  hasPresence: boolean;
  /** 在线或正在运行时状态点为实心。 */
  online: boolean;
  /** 手动行：事件画成细竖条，行名前不画状态点。 */
  operator: boolean;
  /** 按场次运行的端：画场次色块。 */
  session: boolean;
  events: ExperienceEvent[];
  sessions: LaneSessionBlock[];
  /** 这个端最近一场已结束的场次（任意日期，取自最近十场；没有则为 null）。 */
  lastEndedSession: CheckoutSession | null;
}

/** 底部“日内时间线”一行里的一个时段块。 */
export interface SlotBlock {
  slotKey: string;
  /** 块上显示的短名：上午/下午/晚上/深夜。 */
  shortName: string;
  startMs: number;
  endMs: number;
  /** sealed=已封存（深色块）；open=进行中（白底红顶边）；later=还没到的时段或没有记录（虚线框）。 */
  state: "sealed" | "open" | "later";
  eventCount: number;
  /** 各来源的条数（按端分组，条数降序）。 */
  sourceCounts: Array<{ branchId: string; count: number }>;
}
