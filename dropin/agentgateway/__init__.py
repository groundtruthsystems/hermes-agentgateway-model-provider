"""Drop-in installation shim for the agentgateway OAuth model provider.

Copy this directory to ``$HERMES_HOME/plugins/model-providers/agentgateway/`` when
installing without pip. Hermes Agent discovers a plugin by importing its
``__init__.py`` and expects registration to happen as an import side effect, so
this shim provides exactly that.

The installed package itself is deliberately side-effect-free on import, which is
why the call is here rather than in ``hermes_agentgateway_provider/__init__.py``:
importing the library to inspect or test it must not require a fully configured
environment.

The distribution must still be importable — install it with
``uv pip install hermes-agentgateway-model-provider`` (or point PYTHONPATH at it)
and use this shim only to trigger discovery.
"""

from hermes_agentgateway_provider import register

register()
