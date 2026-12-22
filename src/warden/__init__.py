import os

# LiteLLM otherwise downloads its price list from GitHub at import, from native code the egress guard cannot see.
# The list bundled with the pinned version also makes prices and the cost cap repeatable.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "true")
