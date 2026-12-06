// Vendor presets for the provider editor. Model IDs are common starting points; "获取可用模型" reads the live catalog.
export const API_PROTOCOLS = [
  ['openai-chat', 'OpenAI Chat Completions', '大多数兼容网关、DeepSeek、通义、智谱、Kimi、豆包、OpenRouter、Ollama'],
  ['openai-responses', 'OpenAI Responses', 'OpenAI 官方的新接口，支持思考摘要'],
  ['anthropic', 'Anthropic Messages', 'Claude 官方接口及兼容网关'],
  ['gemini', 'Google Gemini', 'Gemini 官方 generateContent 接口']
];

export const PRESETS = [
  { kind: 'deepseek', name: 'DeepSeek', url: 'https://api.deepseek.com', api: 'openai-chat', models: ['deepseek-chat', 'deepseek-reasoner'] },
  { kind: 'openai', name: 'OpenAI', url: 'https://api.openai.com/v1', api: 'openai-responses', models: ['gpt-5', 'gpt-5-mini'] },
  { kind: 'anthropic', name: 'Claude', url: 'https://api.anthropic.com', api: 'anthropic', models: ['claude-sonnet-4-5', 'claude-haiku-4-5'] },
  { kind: 'gemini', name: 'Gemini', url: 'https://generativelanguage.googleapis.com/v1beta', api: 'gemini', models: ['gemini-2.5-pro', 'gemini-2.5-flash'] },
  { kind: 'qwen', name: '通义千问', url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', api: 'openai-chat', models: ['qwen3-max', 'qwen-plus'] },
  { kind: 'zhipu', name: '智谱 GLM', url: 'https://open.bigmodel.cn/api/paas/v4', api: 'openai-chat', models: ['glm-4.6', 'glm-4.5v'] },
  { kind: 'moonshot', name: 'Kimi', url: 'https://api.moonshot.cn/v1', api: 'openai-chat', models: ['kimi-k2-0905-preview'] },
  { kind: 'doubao', name: '豆包', url: 'https://ark.cn-beijing.volces.com/api/v3', api: 'openai-chat', models: [],
    help: '模型 ID 填火山方舟控制台中的模型名或推理接入点 ID。' },
  { kind: 'siliconflow', name: '硅基流动', url: 'https://api.siliconflow.cn/v1', api: 'openai-chat', models: ['deepseek-ai/DeepSeek-V3'] },
  { kind: 'openrouter', name: 'OpenRouter', url: 'https://openrouter.ai/api/v1', api: 'openai-chat', models: [] },
  { kind: 'xai', name: 'xAI Grok', url: 'https://api.x.ai/v1', api: 'openai-chat', models: ['grok-4'] },
  { kind: 'ollama', name: 'Ollama 本机', url: 'http://localhost:11434/v1', api: 'openai-chat', models: [],
    help: '本机运行的 Ollama 不需要 API 密钥。点「获取可用模型」读取已下载的模型。' },
  { kind: 'custom', name: '自定义', url: '', api: 'openai-chat', models: [],
    help: '填写任意兼容接口的地址，并选择它使用的 API 协议。' }
];

export const presetFor = kind => PRESETS.find(item => item.kind === kind) || PRESETS.at(-1);
export const protocolName = api => API_PROTOCOLS.find(([value]) => value === api)?.[1] || 'OpenAI Chat Completions';
