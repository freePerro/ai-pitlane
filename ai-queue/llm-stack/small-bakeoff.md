# llm-stack small-model bake-off

_run at 2026-08-30 08:54_

endpoints: {'http://127.0.0.1:11440': ['diffusiongemma-26b', 'gemma-4-12b', 'ornith-1.5-35b', 'ornith-1.5-9b', 'qwen3.5-4b', 'qwen3.5-4b-awq', 'qwen3.8-27b', 'qwen3.8-9b-distill']}

## ornith-1.5-9b

status: OK · wall 175.5 s

```
== ornith-1.5-9b @ http://127.0.0.1:11440 [thinking off]
short   : ttft=56.49s total=56.51s tokens=2 -> 'ok'
code    : ttft=0.07s total=92.2s tokens=4096 decode=44.5 tok/s prompt=101
  first 300 chars: ```python\nimport re\n\ndef parse_door_size(s: str) -> tuple[int, int]:\n    s = s.strip()\n    # Format: "16 ft by 7 ft" or "16 feet and 8 inches"\n    ft_parts = re.findall(r'(\d+)\s*feet?', s, re.IGNORECASE)\n    if ft_parts:\n        ft = int(ft_parts[0])\n        st = ft * 12\n        inch_parts = re.fin
  saved: ~/llm-stack/logs/replies/ornith-1.5-9b-nothink-pitlane.md (final answer 10935 chars, reasoning 0 chars)
long    : prompt=6107 ttft=1.67s (prefill≈3658 tok/s) decode=43.8 tok/s
cached  : second turn ttft=0.14s (prefix cache)
tools   : OK -> '[{"id": "chatcmpl-tool-af826e4bccdf3bed", "type": "function", "function": {"name": "get_order_status", "arguments": "{\\"order_number\\": \\"GDX-4471\\"}"}}]'
anthropic: FAIL -> ''
```

## qwen3.8-9b-distill

status: OK · wall 103.9 s

```
== qwen3.8-9b-distill @ http://127.0.0.1:11440 [thinking off]
short   : ttft=55.31s total=55.34s tokens=2 -> 'ok'
code    : ttft=0.07s total=22.4s tokens=1007 decode=45.0 tok/s prompt=101
  first 300 chars: ```python\nimport re\nfrom typing import Tuple\n\n\ndef parse_door_size(s: str) -> Tuple[int, int]:\n    """\n    Parse garage-door size strings into a tuple of (width_in, height_in) in inches.\n\n    Supported formats:\n        - "16x7"\n        - "16' x 7'"\n        - "16 ft by 7 ft"\n        - "192\" x 84\""\n
  saved: ~/llm-stack/logs/replies/qwen3.8-9b-distill-nothink-pitlane.md (final answer 3104 chars, reasoning 0 chars)
long    : prompt=6107 ttft=1.65s (prefill≈3692 tok/s) decode=44.3 tok/s
cached  : second turn ttft=0.15s (prefix cache)
tools   : OK -> '[{"id": "chatcmpl-tool-881d617c35686cf5", "type": "function", "function": {"name": "get_order_status", "arguments": "{\\"order_number\\": \\"GDX-4471\\"}"}}]'
anthropic: FAIL -> ''
```

## qwen3.5-4b

status: OK · wall 119.9 s

```
== qwen3.5-4b @ http://127.0.0.1:11440 [thinking off]
short   : ttft=50.45s total=50.46s tokens=2 -> 'ok'
code    : ttft=0.06s total=54.0s tokens=4096 decode=75.9 tok/s prompt=101
  first 300 chars: ```python\nimport re\n\ndef parse_door_size(s: str) -> tuple[int, int]:\n    """\n    Parses garage-door sizes like "16x7", "16' x 7'", "16 ft by 7 ft", "192\" x 84\"" \n    into (width_in, height_in) in inches.\n    \n    Handles:\n    - Numeric only (assumed inches)\n    - Numeric + feet (ft, ', space-separ
  saved: ~/llm-stack/logs/replies/qwen3.5-4b-nothink-pitlane.md (final answer 13496 chars, reasoning 0 chars)
long    : prompt=6107 ttft=0.96s (prefill≈6329 tok/s) decode=74.6 tok/s
cached  : second turn ttft=0.09s (prefix cache)
tools   : OK -> '[{"id": "chatcmpl-tool-b1b8049b177aa9d0", "type": "function", "function": {"name": "get_order_status", "arguments": "{\\"order_number\\": \\"GDX-4471\\"}"}}]'
anthropic: FAIL -> ''
```

## gemma-4-12b

status: OK · wall 73.8 s

```
== gemma-4-12b @ http://127.0.0.1:11440 [thinking off]
short   : ttft=55.30s total=55.31s tokens=2 -> 'ok'
code    : ttft=0.07s total=6.2s tokens=483 decode=78.6 tok/s prompt=109
  first 300 chars: ```python\nimport re\n\ndef parse_door_size(s: str) -> tuple[int, int]:\n    # Regex to find numbers and their associated units (ft, ', ", feet)\n    # Matches: 16, 16', 16", 16 ft, 16 feet\n    pattern = r"(\d+)\s*(?:'|\"|ft|feet|inch|inches)?"\n    matches = re.findall(pattern, s.lower())\n    \n    def co
  saved: ~/llm-stack/logs/replies/gemma-4-12b-nothink-pitlane.md (final answer 1253 chars, reasoning 0 chars)
long    : prompt=6116 ttft=2.69s (prefill≈2275 tok/s) decode=71.0 tok/s
cached  : second turn ttft=0.09s (prefix cache)
tools   : OK -> '[{"id": "chatcmpl-tool-b1bf3ff1fbd653bd", "type": "function", "function": {"name": "get_order_status", "arguments": "{\\"order_number\\": \\"GDX-4471\\"}"}}]'
anthropic: OK -> 'Hello, how are?'
```

## qwen3.5-4b-awq

status: OK · wall 62.2 s

```
== qwen3.5-4b-awq @ http://127.0.0.1:11440 [thinking off]
short   : ttft=47.46s total=47.47s tokens=2 -> 'ok'
code    : ttft=0.05s total=7.2s tokens=1252 decode=174.5 tok/s prompt=101
  first 300 chars: ```python\nimport re\n\ndef parse_door_size(s: str) -> tuple[int, int]:\n    """\n    Parses garage-door sizes like "16x7", "16' x 7'", "16 ft by 7 ft", "192\" x 84\""\n    into (width_in, height_in) in inches.\n    \n    Supported formats:\n    - Plain numbers: "10x10"\n    - With units: "10' 9\"", "10'09\""
  saved: ~/llm-stack/logs/replies/qwen3.5-4b-awq-nothink-pitlane.md (final answer 4578 chars, reasoning 0 chars)
long    : prompt=6107 ttft=0.90s (prefill≈6818 tok/s) decode=164.5 tok/s
cached  : second turn ttft=0.08s (prefix cache)
tools   : OK -> '[{"id": "chatcmpl-tool-824087a97eb11a14", "type": "function", "function": {"name": "get_order_status", "arguments": "{\\"order_number\\": \\"GDX-4471\\"}"}}]'
anthropic: FAIL -> ''
```
