/** 阻尼弹簧物理引擎：为界面中的核心动效提供真正可打断、动量连续的驱动。
 *
 * 为什么不用固定时长的 CSS 贝塞尔曲线：
 * - 固定时长曲线在中途改变目标时会丢掉当前速度、生硬折返或必须等旧动画结束；
 * - 弹簧只记录每个通道此刻的真实位置与速度，随时换目标都从当前位置带着惯性平滑转向，
 *   全部通道落定在精度阈值内即自动停掉帧循环，空闲时零占用。
 *
 * 积分采用 4ms 固定子步长的半隐式欧拉（帧间隔钳位到 32ms），
 * 无论 60Hz 还是 240Hz 显示器，运动轨迹一致且不会数值发散。
 */

export interface SpringConfig {
  /** 刚度（越大回弹越快）。 */
  stiffness: number;
  /** 阻尼（越大收敛越稳、过冲越小）。 */
  damping: number;
  /** 质量，默认 1。 */
  mass?: number;
  /** 静止判定阈值（位置与速度均小于此值即视为落定）。 */
  precision?: number;
}

/** 常用弹簧预设：按元素体量与反馈节奏分档。 */
export const SPRINGS = {
  /** 指示条、选中框：干脆利落，带一点克制的弹性。 */
  SNAPPY: { stiffness: 460, damping: 32, mass: 1, precision: 0.1 } as SpringConfig,
  /** 整页切换：大面积流体推进，几乎不过冲，中途掉头自然。 */
  PAGE: { stiffness: 320, damping: 30, mass: 1, precision: 0.15 } as SpringConfig,
  /** 局部内容切换（纪要、日期、详情）：紧凑迅速。 */
  SWAP: { stiffness: 380, damping: 32, mass: 1, precision: 0.1 } as SpringConfig,
  /** 对话框进出（归一化 0–1 进度）：轻快柔和。 */
  DIALOG: { stiffness: 360, damping: 28, mass: 1, precision: 0.002 } as SpringConfig,
  /** 滚动里程表数字轮：带机械惯性，连续翻动时顺滑衔接。 */
  DIGIT: { stiffness: 260, damping: 24, mass: 1, precision: 0.002 } as SpringConfig,
  /** 时间图规划块取消拖动时的回弹。 */
  PLAN: { stiffness: 420, damping: 28, mass: 1, precision: 0.08 } as SpringConfig,
};

/** 用户是否在系统里关掉了动效。 */
export function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

interface ChannelState {
  value: number;
  target: number;
  velocity: number;
  precision: number;
}

/** 固定子步长（秒）与单帧最大步长（秒）：子步长保证数值稳定，64ms 钳位确保偶发掉帧时不拖慢物理节奏。 */
const SUB_STEP_SEC = 0.004;
const MAX_FRAME_SEC = 0.064;

export interface SpringGroupOptions<K extends string> {
  /** 默认弹簧参数。 */
  config?: SpringConfig;
  /** 各通道独立静止阈值（如像素通道 0.15、透明度通道 0.003）。 */
  precisions?: Partial<Record<K, number>>;
  /** 每帧位置变化时的回调，用于把新值写入 DOM。 */
  onUpdate: (values: Record<K, number>) => void;
}

export interface TargetOptions {
  /** 本次过渡可临时覆盖弹簧参数（例如退场比入场更干脆）。 */
  config?: SpringConfig;
  /** 仅当本次目标完整落定且未被后续目标打断时触发。 */
  onRest?: () => void;
}

/** 多通道联动弹簧：同一元素的多个属性（如 x / y / w / h 或 x / scale / opacity）共享一趟帧循环。 */
export class SpringGroup<K extends string> {
  private readonly keys: K[];
  private readonly channels: Record<K, ChannelState>;
  private config: SpringConfig;
  private readonly onUpdate: (values: Record<K, number>) => void;

  private raf = 0;
  private lastTime = 0;
  /** 目标代次：每次设置新目标或瞬移时递增，旧回调据此识别自己已被打断。 */
  private generation = 0;
  private restCallback: (() => void) | null = null;

  constructor(initial: Record<K, number>, options: SpringGroupOptions<K>) {
    this.keys = Object.keys(initial) as K[];
    this.config = options.config ?? SPRINGS.SNAPPY;
    this.onUpdate = options.onUpdate;
    const defaultPrecision = this.config.precision ?? 0.01;
    const channels = {} as Record<K, ChannelState>;
    for (const key of this.keys) {
      const val = initial[key];
      channels[key] = {
        value: val,
        target: val,
        velocity: 0,
        precision: options.precisions?.[key] ?? defaultPrecision,
      };
    }
    this.channels = channels;
  }

  /** 读取当前所有通道的实时位置。 */
  getValues(): Record<K, number> {
    const out = {} as Record<K, number>;
    for (const key of this.keys) out[key] = this.channels[key].value;
    return out;
  }

  /** 是否仍在物理积分运行中。 */
  isRunning(): boolean {
    return this.raf !== 0;
  }

  /** 瞬移到指定位置并清零速度（首帧初始化或无障碍降级时使用），同时取消未落定的旧回调。 */
  jump(values: Partial<Record<K, number>>): void {
    this.generation += 1;
    this.restCallback = null;
    this.cancelLoop();
    for (const key of this.keys) {
      const next = values[key];
      if (next !== undefined) {
        const ch = this.channels[key];
        ch.value = next;
        ch.target = next;
        ch.velocity = 0;
      }
    }
    this.onUpdate(this.getValues());
  }

  /** 给指定通道叠加初速度，用于强化推拉或甩动的手感。 */
  addVelocity(velocities: Partial<Record<K, number>>): void {
    for (const key of this.keys) {
      const dv = velocities[key];
      if (dv !== undefined) this.channels[key].velocity += dv;
    }
  }

  /** 更新目标值并保持现有位置与速度连续；若正在运动中则无缝转向，旧的 onRest 自动作废。 */
  setTarget(targets: Partial<Record<K, number>>, opts?: TargetOptions): void {
    this.generation += 1;
    const gen = this.generation;
    if (opts?.config) this.config = opts.config;

    for (const key of this.keys) {
      const next = targets[key];
      if (next !== undefined) this.channels[key].target = next;
    }

    // 关掉了动效时直接到位并立刻触发落定回调，不跑帧循环。
    if (prefersReducedMotion()) {
      this.cancelLoop();
      this.restCallback = null;
      for (const key of this.keys) {
        const ch = this.channels[key];
        ch.value = ch.target;
        ch.velocity = 0;
      }
      this.onUpdate(this.getValues());
      if (gen === this.generation) opts?.onRest?.();
      return;
    }

    this.restCallback = opts?.onRest ?? null;

    // 如果已经在目标阈值内且基本静止，直接收敛到位并触发回调，不空转一帧。
    if (this.isSettled()) {
      this.snapToTargets();
      this.cancelLoop();
      this.onUpdate(this.getValues());
      const cb = this.restCallback;
      this.restCallback = null;
      if (gen === this.generation) cb?.();
      return;
    }

    if (!this.raf) {
      this.lastTime = performance.now();
      this.raf = window.requestAnimationFrame(this.tick);
    }
  }

  /** 停止帧循环并作废待触发回调，但保留当前位置与速度，组件卸载或暂停时调用。 */
  stop(): void {
    this.generation += 1;
    this.restCallback = null;
    this.cancelLoop();
  }

  private cancelLoop(): void {
    if (this.raf) {
      window.cancelAnimationFrame(this.raf);
      this.raf = 0;
    }
  }

  private isSettled(): boolean {
    for (const key of this.keys) {
      const ch = this.channels[key];
      const dx = Math.abs(ch.target - ch.value);
      const dv = Math.abs(ch.velocity);
      // 速度阈值放宽到位置阈值的 12 倍（对应约 80ms 内位移小于阈值），避免尾段肉眼不可见的拖尾。
      if (dx > ch.precision || dv > ch.precision * 12) return false;
    }
    return true;
  }

  private snapToTargets(): void {
    for (const key of this.keys) {
      const ch = this.channels[key];
      ch.value = ch.target;
      ch.velocity = 0;
    }
  }

  private readonly tick = (now: number): void => {
    this.raf = 0;
    const rawDt = Math.max(0, (now - this.lastTime) / 1000);
    this.lastTime = now;
    let remaining = Math.min(MAX_FRAME_SEC, rawDt || 1 / 60);

    const k = this.config.stiffness;
    const c = this.config.damping;
    const m = this.config.mass ?? 1;

    // 按固定 4ms 子步长积分：把长帧切细，弹簧响应稳定无漂移。
    while (remaining > 0) {
      const dt = Math.min(SUB_STEP_SEC, remaining);
      remaining -= dt;
      for (const key of this.keys) {
        const ch = this.channels[key];
        const force = -k * (ch.value - ch.target) - c * ch.velocity;
        ch.velocity += (force / m) * dt;
        ch.value += ch.velocity * dt;
      }
    }

    if (this.isSettled()) {
      this.snapToTargets();
      this.onUpdate(this.getValues());
      const gen = this.generation;
      const cb = this.restCallback;
      this.restCallback = null;
      if (gen === this.generation) cb?.();
      return;
    }

    this.onUpdate(this.getValues());
    this.raf = window.requestAnimationFrame(this.tick);
  };
}
