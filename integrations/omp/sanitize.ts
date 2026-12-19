/** 出站内容的公共清洗与匿名化：只产出白名单字段需要的有界文本。 */
import { createHmac, randomBytes } from "node:crypto";
import type { AskOption, AskQuestion, Attention, InteractionDetail } from "./wire.ts";

// 两代宿主表单解析器共同提供的字段；不依赖已迁移的宿主类型路径。
type FormSpan = { text: string };
type ChoiceField = { kind: "choice"; name: string; multi: boolean; options: { label: FormSpan[]; checked: boolean; disabled: boolean }[] };
type FormField = ChoiceField | { kind: "text"; name: string };
type HtmlForm = { fields: FormField[] };
type HtmlFormReader = {
  parseHtmlForm: (html: string) => HtmlForm;
  spansText: (spans: readonly FormSpan[]) => string;
  fieldQuestions: (form: HtmlForm) => Map<FormField, string>;
  isArrayChoice: (field: ChoiceField) => boolean;
};

let htmlForm: HtmlFormReader | undefined;
const legacyForm = "@oh-my-pi/pi-tui/html-form";
// OMP 19 的加载器在执行 try/catch 前拒绝旧路径的字面量导入。
// OMP 18 的编译版通过自身的虚拟模块提供旧解析器；源码安装则使用旧包路径。
for (const load of [
  () => Promise.all([
    import("@oh-my-pi/pi-coding-agent/tools/html-form/parse"),
    import("@oh-my-pi/pi-coding-agent/tools/html-form/data"),
  ]),
  () => Promise.all([
    // @ts-expect-error OMP 18 编译版的内置虚拟模块。
    import("omp-legacy-pi-bundled:@oh-my-pi/pi-tui/html-form/parse"),
    // @ts-expect-error OMP 18 编译版的内置虚拟模块。
    import("omp-legacy-pi-bundled:@oh-my-pi/pi-tui/html-form/data"),
  ]),
  () => Promise.all([import(`${legacyForm}/parse`), import(`${legacyForm}/data`)]),
]) {
  try {
    const [{ parseHtmlForm, spansText }, { fieldQuestions, isArrayChoice }] = await load();
    // OMP 18 与 19 的解析器均提供上面声明的公共字段。
    htmlForm = { parseHtmlForm, spansText, fieldQuestions, isArrayChoice } as HtmlFormReader;
    break;
  } catch { /* 此宿主没有对应版本的解析器。 */ }
}
export const hasHtmlForm = htmlForm !== undefined;

/** 进程内随机盐：同一进程的多个会话工厂共享，用于匿名关联会话与代理身份。 */
const salt = randomBytes(32);

export function ref(): string { return randomBytes(16).toString("hex"); }
export function anonymous(value: string): string { return createHmac("sha256", salt).update(value).digest("hex").slice(0, 32); }
export const ABSOLUTE_OR_URL = /(?:^|\s|\/)(?:[A-Za-z]:[\\/]|[~\\/])|[`"'“‘「『](?:[A-Za-z]:[\\/]|~[\\/]|[\\/])|https?:\/\//;
/**
 * 名称与交互内容的公共清洗：去控制字符、压缩空白；URL 和绝对／用户目录路径整段替换为 …，
 * 相对路径（如 `core/omp.py`）保留。模型名不做替换，含路径即舍弃。
 */
export function text(value: unknown, limit = 96, model = false): string | undefined {
  if (typeof value !== "string") return;
  let clean = value.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "").replace(/\s+/gu, " ").replace(/[\p{Cc}\p{Cf}]/gu, "").trim();
  if (!model) clean = clean
    // 引号或行内代码中的路径可能含空格，先按整段替换，保留后面的正文与相对路径。
    .replace(/([`"'])(?:[A-Za-z]:[\\/]|~[\\/]|[\\/]).*?\1|[“‘「『](?:[A-Za-z]:[\\/]|~[\\/]|[\\/])[^“‘「『”’」』]*[”’」』]/gu, "…")
    .replace(/https?:\/\/\S+/g, "…").replace(/(^|\s)(?:[A-Za-z]:[\\/]|~[\\/]|[\\/])\S*/g, "$1…").trim();
  if (!clean || /^[…\s]+$/.test(clean) || ABSOLUTE_OR_URL.test(clean)) return;
  return Array.from(clean).slice(0, limit).join("").trim() || undefined;
}
export type AttentionInput = Pick<Attention, "urgency" | "blocksProgress"> & { key: string; summary: string; decisions: string[] };

function bounded(value: unknown, max: number): value is string {
  return typeof value === "string" && value.length <= 2 * max && !!value.trim() && Array.from(value).length <= max;
}

export function validAttention(input: unknown): input is AttentionInput {
  if (!input || typeof input !== "object") return false;
  const { key, summary, decisions, urgency, blocksProgress } = input as AttentionInput;
  return bounded(key, 64) && bounded(summary, 200)
    && Array.isArray(decisions) && decisions.length >= 1 && decisions.length <= 8 && decisions.every(item => bounded(item, 200))
    && (urgency === "normal" || urgency === "urgent") && typeof blocksProgress === "boolean" && Object.keys(input).length === 5;
}

/** 清洗后缺任何一项则整条只发计数，避免摘要与实际事项不匹配。 */
export function attentionDetail(input: AttentionInput, mode: "strict" | "summary"): Attention {
  const { urgency, blocksProgress } = input;
  const minimal = { urgency, blocksProgress, decisionCount: input.decisions.length };
  if (mode === "strict") return minimal;
  const summary = text(input.summary, 200);
  if (!summary) return minimal;
  const decisions = input.decisions.map(item => text(item, 200));
  return decisions.every(item => item !== undefined) ? { ...minimal, summary, decisions } : minimal;
}

/** ask 与 OpenCode 问题卡一致：兼容 OMP < 18.18.3 的 questions[] 与 >= 18.18.3 的 HTML 表单；最多 4 题、每题 8 个选项，不读取答案。 */
export function askDetail(input: unknown): InteractionDetail | undefined {
  if (typeof input !== "object" || input === null) return;
  const raw = "questions" in input ? input.questions : undefined;
  if (Array.isArray(raw)) {
    if (!raw.length) return;
    const questions: AskQuestion[] = [];
    for (const item of raw.slice(0, 4)) {
      if (typeof item !== "object" || item === null) continue;
      const questionText = text("question" in item ? item.question : undefined, 300);
      if (!questionText) continue;
      const header = text("header" in item ? item.header : undefined, 40);
      const multi = "multi" in item && item.multi === true;
      const options: AskOption[] = [];
      const rawOptions = "options" in item ? item.options : undefined;
      const recommended = "recommended" in item ? item.recommended : undefined;
      if (Array.isArray(rawOptions)) rawOptions.slice(0, 8).forEach((option, index) => {
        if (typeof option !== "object" || option === null) return;
        const label = text("label" in option ? option.label : undefined, 80);
        if (!label || options.some(existing => existing.label === label)) return;
        const description = text("description" in option ? option.description : undefined, 200);
        options.push({ label, ...(description ? { description } : {}), ...(recommended === index ? { recommended: true as const } : {}) });
      });
      questions.push({ text: questionText, ...(header ? { header } : {}), ...(multi ? { multi: true as const } : {}), ...(options.length ? { options } : {}) });
    }
    return questions.length ? { questionCount: Math.min(raw.length, 99), questions } : undefined;
  }
  const html = "html" in input ? input.html : undefined;
  if (typeof html !== "string" || !html.trim() || !htmlForm) return;
  try {
    const form = htmlForm.parseHtmlForm(html);
    const named = form.fields.filter(field => Boolean(field.name));
    if (!named.length) return;
    const labels = htmlForm.fieldQuestions(form);
    const questions: AskQuestion[] = [];
    for (const field of named.slice(0, 4)) {
      const questionText = text(labels.get(field) ?? field.name, 300);
      if (!questionText) continue;
      if (field.kind !== "choice") {
        questions.push({ text: questionText });
        continue;
      }
      const enabled = field.options.filter(option => !option.disabled);
      const checked = enabled.filter(option => option.checked);
      const recommendedOption = checked.length === 1 ? checked[0] : undefined;
      const options: AskOption[] = [];
      for (const option of enabled) {
        if (options.length >= 8) break;
        const label = text(htmlForm.spansText(option.label), 80);
        if (!label || options.some(existing => existing.label === label)) continue;
        options.push({ label, ...(option === recommendedOption ? { recommended: true as const } : {}) });
      }
      const multi = htmlForm.isArrayChoice(field);
      questions.push({ text: questionText, ...(multi ? { multi: true as const } : {}), ...(options.length ? { options } : {}) });
    }
    return questions.length ? { questionCount: Math.min(named.length, 99), questions } : undefined;
  } catch {
    return;
  }
}
