-- s028: canonical model ids for every model name stored so far (B10). Data only.
INSERT OR IGNORE INTO model_aliases (alias, provider, canonical_model_id, quantization, source) VALUES
 ('Mistral-7B-Instruct-v0.3', 'vllm_local',      'mistralai/Mistral-7B-Instruct-v0.3', NULL, 'served name of the HF id'),
 ('Mistral-7B-Instruct-v0.3', 'vllm_remote',     'mistralai/Mistral-7B-Instruct-v0.3', NULL, 'served name of the HF id'),
 ('Mistral-7B-Instruct-v0.3', 'sglang_remote',   'mistralai/Mistral-7B-Instruct-v0.3', NULL, 'served name of the HF id'),
 ('meta/llama-3.1-8b-instruct', 'nvidia_nim',    'meta-llama/Llama-3.1-8B-Instruct',   NULL, 'NIM catalogue name'),
 ('meta/llama-3.3-70b-instruct', 'nvidia_nim',   'meta-llama/Llama-3.3-70B-Instruct',  NULL, 'NIM catalogue name'),
 ('llama-3.3-70b-versatile', 'groq',             'meta-llama/Llama-3.3-70B-Instruct',  NULL, 'Groq catalogue name'),
 ('tinyllama-1b-gguf', 'llama_cpp',              'TinyLlama/TinyLlama-1.1B-Chat-v1.0', 'gguf', 'local gguf file'),
 ('tinyllama', 'llamacpp_remote',                'TinyLlama/TinyLlama-1.1B-Chat-v1.0', 'gguf', 'local gguf file'),
 ('Qwen3-30B-A3B-Instruct-2507-FP8', 'vllm_local', 'Qwen/Qwen3-30B-A3B-Instruct-2507-FP8', 'fp8', 'served name of the HF id'),
 ('Qwen3-4B-Instruct-2507', 'vllm_local',        'Qwen/Qwen3-4B-Instruct-2507',        NULL, 'served name of the HF id');
