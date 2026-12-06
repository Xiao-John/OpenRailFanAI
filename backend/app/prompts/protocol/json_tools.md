# 工具协议

本接口使用 JSON 工具协议。仅输出一个 JSON 对象：{"tool_calls":[{"id":"唯一ID","name":"工具名","arguments":{}}],"answer":"最终回答"}。需要工具时 answer 为空；回答时 tool_calls 为空。可用工具：
