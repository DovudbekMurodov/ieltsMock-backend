"""The "Folder" field on every content form, and the searchable picker it uses.

A folder is a ``content.Pack``. Each form offers only the folders of its own
skill; the reading/listening form offers both and checks the pair in
``clean()``, so a reading test can never be filed in a listening folder however
the request was built. Whether the user may edit content at all is decided
before the form is reached (``staff_required`` maps these URLs to Content).
"""

import json

from django import forms
from django.db.models import Max
from django.template.loader import render_to_string
from django.urls import reverse

from apps.content.models import Pack

NO_FOLDER = "Papkasiz"
WRONG_SKILL = "Bu papka boshqa bo'limga tegishli."


def picker_options(folders):
    """Folders as the picker wants them: ``folders`` is a queryset or a list."""
    if hasattr(folders, "values"):
        rows = folders.values("pk", "title", "skill")
        return [{"id": str(r["pk"]), "title": r["title"], "skill": r["skill"]} for r in rows]
    return [{"id": str(f.pk), "title": f.title, "skill": f.skill} for f in folders]


def render_picker(
    name,
    *,
    options,
    value="",
    input_id=None,
    skill=None,
    skill_source=None,
    none_value="",
    placeholder="Papkani tanlang…",
    required=False,
    up=False,
):
    """The combobox's HTML. ``none_value`` is what "Papkasiz" posts as."""
    config = {
        "options": options,
        "value": None if value is None else str(value),
        "skill": skill,
        "skillSource": skill_source,
        "noneValue": none_value,
        "noneLabel": NO_FOLDER,
        "placeholder": placeholder,
        "createUrl": reverse("dashboard:hx-folder-create", args=["__skill__"]),
    }
    return render_to_string(
        "dashboard/widgets/folder_picker.html",
        {
            "name": name,
            "id": input_id or f"id_{name}",
            "value": "" if value is None else str(value),
            "required": required,
            "up": up,
            "config": json.dumps(config),
        },
    )


class FolderPicker(forms.Widget):
    """A combobox: type to filter, arrows and Enter to choose, Escape to close.

    It posts one hidden input with the folder id (empty for "Papkasiz"), so a
    form that autosaves on ``change`` sees a single change once a folder is
    picked, not one per keystroke in the filter box.
    """

    def __init__(self, *, skill=None, skill_source=None, attrs=None):
        self.skill = skill
        # The id of a skill <select> on the same form: the list follows it.
        self.skill_source = skill_source
        super().__init__(attrs)

    def render(self, name, value, attrs=None, renderer=None):
        attrs = self.build_attrs(self.attrs, attrs)
        queryset = getattr(self.choices, "queryset", None)
        return render_picker(
            name,
            options=picker_options(queryset) if queryset is not None else [],
            value="" if value in (None, "") else value,
            input_id=attrs.get("id"),
            skill=self.skill,
            skill_source=self.skill_source,
        )

    def value_from_datadict(self, data, files, name):
        return data.get(name) or None


def folder_field(skills, *, skill_source=None):
    return forms.ModelChoiceField(
        queryset=Pack.objects.filter(skill__in=skills).order_by("order", "title", "pk"),
        required=False,
        label="Papka",
        empty_label=NO_FOLDER,
        widget=FolderPicker(
            skill=skills[0] if len(skills) == 1 else None, skill_source=skill_source
        ),
    )


def next_position(model, folder):
    if folder is None:
        return None
    top = model.objects.filter(pack=folder).aggregate(m=Max("pack_position"))["m"]
    return (top or 0) + 1


class FolderFormMixin:
    """Adds ``pack`` to a ModelForm and files the item at the end of a new folder.

    Set ``folder_skills`` (the folders offered) and, when the form has its own
    skill field, ``skill_field`` (checked against the folder in ``clean``).
    """

    folder_skills: tuple[str, ...] = ()
    skill_field: str | None = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        source = f"id_{self.skill_field}" if self.skill_field else None
        self._original_pack_id = self.instance.pack_id
        if self.is_bound and "pack" not in self.data:
            # A post that doesn't carry the field (an older page, a script)
            # leaves the folder alone rather than emptying it.
            del self.fields["pack"]
            return
        self.fields["pack"] = folder_field(self.folder_skills, skill_source=source)

    def clean(self):
        cleaned = super().clean()
        if "pack" in self.fields:
            folder = cleaned.get("pack")
        else:
            folder = self.instance.pack if self._original_pack_id else None
        if folder is not None and self.skill_field:
            skill = cleaned.get(self.skill_field)
            if skill and folder.skill != skill:
                field = "pack" if "pack" in self.fields else self.skill_field
                self.add_error(field, WRONG_SKILL)
        return cleaned

    def place_in_folder(self, item):
        """Called before the item is saved: a new folder puts it last."""
        if item.pack_id != self._original_pack_id:
            item.pack_position = next_position(type(item), item.pack)
