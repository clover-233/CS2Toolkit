"""Keep model-specific action bindings when changing the model in a profile."""
from copy import deepcopy
import re

ACTION_KEYS = ('idle_animation', 'bindings', 'events')


def _signature(name):
    # Common exported clips differ only in a numbered animation-set prefix.
    return re.sub(r'^\d+[_\s.-]+', '', name).casefold()


def adapt_actions(config, names):
    """Map exact/uniquely equivalent clips; retain unsupported names for editing.

    No fuzzy guesses: e.g. two attack variants cannot silently replace each other.
    """
    names = list(names)
    def mapped(name):
        if not isinstance(name, str) or not name or name in names:
            return name
        matches = [candidate for candidate in names if _signature(candidate) == _signature(name)]
        return matches[0] if len(matches) == 1 else name
    config['idle_animation'] = mapped(config.get('idle_animation', ''))
    for key in ('bindings', 'events'):
        items = config.get(key)
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict):
                item['animation'] = mapped(item.get('animation', ''))


def switch_model(config, new_model, names):
    """Snapshot the outgoing model; restore a visited model or adapt a new one."""
    stored = config.get('model_actions')
    snapshots = deepcopy(stored) if isinstance(stored, dict) else {}
    old_model = config.get('model')
    if old_model:
        snapshots[old_model] = {key: deepcopy(config.get(key)) for key in ACTION_KEYS}
    saved = snapshots.get(new_model)
    for key in ACTION_KEYS:
        if isinstance(saved, dict) and key in saved:
            config[key] = deepcopy(saved[key])
        else:
            config[key] = deepcopy(config.get(key))
    config['model'] = new_model
    config['model_actions'] = snapshots
    adapt_actions(config, names)
