"""Hand out milestone ids: `add` appends a milestone to an epic with the next free id, so no agent picks one."""


def add_milestone(p, epic_id, record, prefix="M"):
    """Append `record` to epic `epic_id` under the next free id with `prefix`, pulling first when the run syncs, with
    an `added` event, and save. Returns the id."""
    raise NotImplementedError


def cmd_add(p, args):
    """add <epic> '<json>' [--prefix R]: prints the new milestone's id."""
    raise NotImplementedError
