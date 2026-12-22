import os

# LiteLLM otherwise downloads its price list from GitHub at import, from native code the egress guard cannot see.
# The list bundled with the pinned version also makes prices and the cost cap repeatable.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "true")

# In its default mode LiteLLM loads any .env it finds into os.environ at import. That would hand a process the logins and
# keys of all the others, after check_env has passed. Set, not defaulted: nothing outside may switch it back on.
os.environ["LITELLM_MODE"] = "PRODUCTION"
