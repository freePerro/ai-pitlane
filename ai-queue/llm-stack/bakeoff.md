# llm-stack bake-off — RTX 3090, one model resident at a time via llama-swap

_run at 2026-08-30 01:40_

Endpoint: `http://127.0.0.1:11440` · offered models: `diffusiongemma-26b, ornith-1.5-35b, qwen3.8-27b`

## qwen3.8-27b

status: OK · wall 94.8 s

```
== qwen3.8-27b @ http://127.0.0.1:11440
short   : ttft=60.65s total=60.70s tokens=8 -> 'The user is asking me to reply with'
code    : ttft=0.17s total=22.8s tokens=4344 decode=192.2 tok/s prompt=129
  first 300 chars: Let me think about this problem carefully.\n\nI need to parse garage door sizes in various formats:\n1. "16x7" - bare numbers, assumed to be feet\n2. "16' x 7'" - feet notation\n3. "16 ft by 7 ft" - spelled out feet\n4. "192\" x 84\"" - inches notation\n\nI need to handle feet, inches, and mixed forms.\n\nLet
  saved: ~/llm-stack/logs/replies/qwen3.8-27b-pitlane.md (final answer 2359 chars, reasoning 8982 chars)
long    : prompt=6135 ttft=5.24s (prefill≈1170 tok/s) decode=167.3 tok/s
cached  : second turn ttft=0.78s (prefix cache)
tools   : OK -> '[{"id": "chatcmpl-tool-829453734d4e5a81", "type": "function", "function": {"name": "get_order_status", "arguments": "{\\"order_number\\": \\"GDX-4471\\"}"}}]'
anthropic: OK -> 'Hi there friend'
```

## ornith-1.5-35b

status: OK · wall 101.6 s

```
== ornith-1.5-35b @ http://127.0.0.1:11440 [thinking off]
short   : ttft=91.67s total=91.67s tokens=2 -> 'ok'
code    : ttft=0.10s total=3.5s tokens=708 decode=206.4 tok/s prompt=101
  first 300 chars: ```python\nimport re\nimport pytest\n\n\ndef parse_door_size(s: str) -> tuple[int, int]:\n    """Parse a garage-door size into (width_in, height_in), inches.\n\n    Accepts forms like:\n        "16x7", "16' x 7'", "16 ft by 7 ft", "192\" x 84\""\n    Feet ('' or ft or feet) and inches ("" or in or inch) units
  saved: ~/llm-stack/logs/replies/ornith-1.5-35b-nothink-pitlane.md (final answer 2063 chars, reasoning 0 chars)
long    : prompt=6107 ttft=0.91s (prefill≈6706 tok/s) decode=141.6 tok/s
cached  : second turn ttft=0.31s (prefix cache)
tools   : OK -> '[{"id": "chatcmpl-tool-bb6e87b848fdc2f7", "type": "function", "function": {"name": "get_order_status", "arguments": "{\\"order_number\\": \\"GDX-4471\\"}"}}]'
anthropic: OK -> 'Hi there! How are you?'
```

## diffusiongemma-26b

status: OK · wall 76.8 s

```
== diffusiongemma-26b @ http://127.0.0.1:11440 [thinking off]
short   : ttft=n/as total=73.08s tokens=1 -> ''
code    : ttft=1.71s total=3.0s tokens=562 decode=419.4 tok/s prompt=109
  first 300 chars: ```\nimport re\nimport pytest\n\ndef parse_door_size(s: str) -> tuple[int, int]:\n    """\n    Parses garage door strings into (width_inches, height_inches).\n    Handles formats: 16x7, 16' x 7', 16 ft by 7 ft, 192" x 84"\n    """\n    # Normalize string: remove whitespace\n    s = s.lower().strip()\n    \n    
  saved: ~/llm-stack/logs/replies/diffusiongemma-26b-nothink-pitlane.md (final answer 1588 chars, reasoning 0 chars)
tools   : OK -> '[{"id": "chatcmpl-tool-9e4f619ad9b486d4", "type": "function", "function": {"name": "get_order_status", "arguments": "{\\"order_number\\": \\"GDX-4471\\"}"}}]'
anthropic: OK -> 'Hello to you.'
```
