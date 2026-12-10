from django import template

from ..folder_fields import picker_options, render_picker

register = template.Library()


@register.simple_tag
def folder_picker(name, folders, *, skill, none_value="none", input_id=None, up=False):
    """The searchable folder picker outside a Django form (bulk move, delete).

    Returns the template's already escaped output.
    """
    return render_picker(
        name,
        options=picker_options(folders),
        value=None,
        input_id=input_id,
        skill=skill,
        none_value=none_value,
        required=True,
        up=up,
    )
