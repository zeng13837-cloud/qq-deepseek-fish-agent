export interface DynamicFieldDef {
  key: string;
  label: string;
  type: "text" | "textarea" | "tags" | "select";
  placeholder?: string;
  options?: string[];
}

export interface ScenePreset {
  id: "PROJECT_INCUBATION" | "KNOWLEDGE_LEARNING" | "CONTENT_CREATION" | "TECH_RESEARCH";
  name: string;
  badge: string;
  summary: string;
  defaultChunkStrategyId: "short_insight" | "default_paragraph" | "long_document";
  recommendedSearch: {
    vec_weight: number;
    bm25_weight: number;
    min_score: number;
  };
  recommendedRadar: {
    topics: string[];
    keywords: string[];
    focus_directions: string[];
    exclude_terms: string[];
  };
  dynamicFields: DynamicFieldDef[];
  suggestedL1SopHint: string;
}

export const SCENE_PRESETS: ScenePreset[] = [
  {
    id: "PROJECT_INCUBATION",
    name: "群聊问答 / 项目孵化碎片沉淀",
    badge: "短切片高重叠",
    summary: "适合高频头脑风暴与零散对话沉淀，偏短切片与适度重叠防止观点跨句截断。",
    defaultChunkStrategyId: "short_insight",
    recommendedSearch: { vec_weight: 0.65, bm25_weight: 0.35, min_score: 0.2 },
    recommendedRadar: {
      topics: ["产品痛点", "商业模式", "用户需求", "架构方案"],
      keywords: ["痛点", "灵感", "定价", "竞品", "待办"],
      focus_directions: ["可验证假设", "用户原话反馈", "核心分歧点"],
      exclude_terms: ["早安", "吃啥", "表情包", "哈哈"],
    },
    dynamicFields: [
      { key: "pain_point", label: "背景痛点", type: "textarea", placeholder: "群友到底卡在哪个具体环节？" },
      { key: "counter_argument", label: "反驳与质疑", type: "textarea", placeholder: "群内有哪些反对意见或风险提醒？" },
      { key: "next_action", label: "待验证动作", type: "text", placeholder: "下一步需要谁去跑什么验证？" },
    ],
    suggestedL1SopHint: "建议 L1 SOP 优先强调：先总结共识，再保留异议上下文。",
  },
  {
    id: "KNOWLEDGE_LEARNING",
    name: "长文档 / 技术手册 / SOP",
    badge: "长上下文保留",
    summary: "按章节与大段落切片，避免操作步骤与前置条件被腰斩。",
    defaultChunkStrategyId: "long_document",
    recommendedSearch: { vec_weight: 0.6, bm25_weight: 0.4, min_score: 0.25 },
    recommendedRadar: {
      topics: ["SOP规范", "操作手册", "系统设计", "复盘文档"],
      keywords: ["步骤", "前置条件", "注意事项", "规范", "手册"],
      focus_directions: ["完整流程步骤", "边界异常处理", "参数取值建议"],
      exclude_terms: ["闲聊", "刷屏"],
    },
    dynamicFields: [
      { key: "source_author", label: "原文档作者/出处", type: "text", placeholder: "例如：官网文档 / 群友分享 PDF" },
      { key: "key_takeaways", label: "核心结论提炼", type: "textarea", placeholder: "3 句话概括整篇资料的关键价值" },
      { key: "open_questions", label: "存疑待核查点", type: "text", placeholder: "哪些数据或前提尚待确认？" },
    ],
    suggestedL1SopHint: "建议 L1 SOP 强调：引用手册操作时必须附上版本前提与警告提示。",
  },
  {
    id: "CONTENT_CREATION",
    name: "公告制度 / 专有名词精准检索",
    badge: "字面权重增强",
    summary: "提高 BM25 关键词权重与相似度门槛，避免版本号、型号、制度数字被语义模糊误伤。",
    defaultChunkStrategyId: "default_paragraph",
    recommendedSearch: { vec_weight: 0.4, bm25_weight: 0.6, min_score: 0.35 },
    recommendedRadar: {
      topics: ["群规公告", "版本发布", "名词定义", "口径变更"],
      keywords: ["公告", "规定", "禁止", "版本号", "阈值"],
      focus_directions: ["正式对外口径", "精确参数数值", "生效时间点"],
      exclude_terms: ["玩笑", "水聊"],
    },
    dynamicFields: [
      { key: "hook_angle", label: "适用口径/场景", type: "text", placeholder: "适用于群内官方口径还是内部复盘？" },
      { key: "effective_date", label: "生效时间/版本", type: "text", placeholder: "例如：v1.0 / 2026-11 起" },
      { key: "tone_style", label: "表达约束标签", type: "tags", placeholder: "如：严谨、简短、无废话" },
    ],
    suggestedL1SopHint: "建议 L1 SOP 强调：涉及制度数字与版本号必须逐字精准核对。",
  },
  {
    id: "TECH_RESEARCH",
    name: "极速省钱筛选模式 / 技术排障",
    badge: "低功耗降噪",
    summary: "收紧关注雷达过滤非技术水聊，聚焦报错堆栈与可复现根因结论，严控 Token 开销。",
    defaultChunkStrategyId: "default_paragraph",
    recommendedSearch: { vec_weight: 0.5, bm25_weight: 0.5, min_score: 0.3 },
    recommendedRadar: {
      topics: ["故障排障", "性能瓶颈", "安全隔离", "部署运维"],
      keywords: ["Error", "报错", "Docker", "SQLite", "修复"],
      focus_directions: ["报错原貌", "最小复现步骤", "可逆修复命令"],
      exclude_terms: ["哈哈", "打卡", "签到", "斗图"],
    },
    dynamicFields: [
      { key: "stack_tags", label: "技术栈标签", type: "tags", placeholder: "例如：FastAPI, SQLite, Docker" },
      { key: "repro_steps", label: "复现条件", type: "textarea", placeholder: "在什么环境、什么入参下稳定复现？" },
      { key: "root_cause", label: "根因与修复验证", type: "textarea", placeholder: "定位出的根本原因及验证通过的修复方案" },
    ],
    suggestedL1SopHint: "建议 L1 SOP 强调：保留英文原报错文本与精确命令，不虚构未运行的结果。",
  },
];
