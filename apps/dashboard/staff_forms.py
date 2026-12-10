from django import forms
from django.contrib.auth import get_user_model, password_validation

from apps.accounts.models import DashboardSection

from .permissions import Role, roles_for, sections_of

INPUT = {"class": "input"}


def _role_choices(actor, *, include_student):
    return [
        (role, Role.LABELS[role])
        for role in roles_for(actor)
        if include_student or role != Role.STUDENT
    ]


def _email_taken(email, exclude=None):
    users = get_user_model().objects.filter(email__iexact=email)
    if exclude is not None:
        users = users.exclude(pk=exclude.pk)
    return users.exists()


class SectionsField(forms.MultipleChoiceField):
    widget = forms.CheckboxSelectMultiple

    def __init__(self, **kwargs):
        super().__init__(choices=DashboardSection.choices, required=False, **kwargs)


class StaffCreateForm(forms.Form):
    email = forms.EmailField(widget=forms.EmailInput(attrs={**INPUT, "autocomplete": "off"}))
    first_name = forms.CharField(max_length=150, widget=forms.TextInput(attrs=INPUT))
    last_name = forms.CharField(max_length=150, required=False, widget=forms.TextInput(attrs=INPUT))
    role = forms.ChoiceField(widget=forms.Select(attrs=INPUT))
    sections = SectionsField(help_text="Only used for admins. Super admins see everything.")
    password1 = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(attrs={**INPUT, "autocomplete": "new-password"}),
        help_text=password_validation.password_validators_help_text_html(),
    )
    password2 = forms.CharField(
        label="Repeat password",
        strip=False,
        widget=forms.PasswordInput(attrs={**INPUT, "autocomplete": "new-password"}),
    )

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.actor = actor
        self.fields["role"].choices = _role_choices(actor, include_student=False)
        self.fields["role"].initial = Role.ADMIN
        # Offer only what the actor can hand out; the view enforces it again.
        own = sections_of(actor)
        self.fields["sections"].choices = [c for c in DashboardSection.choices if c[0] in own]

    def clean_email(self):
        email = get_user_model().objects.normalize_email(self.cleaned_data["email"]).lower()
        if _email_taken(email):
            raise forms.ValidationError(
                "An account with this email already exists. Open it from Users "
                "and change its role there."
            )
        return email

    def clean(self):
        data = super().clean()
        first, second = data.get("password1"), data.get("password2")
        if first and second and first != second:
            self.add_error("password2", "The two passwords do not match.")
        elif first:
            probe = get_user_model()(
                email=data.get("email", ""),
                first_name=data.get("first_name", ""),
                last_name=data.get("last_name", ""),
            )
            try:
                password_validation.validate_password(first, probe)
            except forms.ValidationError as error:
                self.add_error("password1", error)
        return data


class StaffEditForm(forms.Form):
    email = forms.EmailField(widget=forms.EmailInput(attrs=INPUT))
    first_name = forms.CharField(
        max_length=150, required=False, widget=forms.TextInput(attrs=INPUT)
    )
    last_name = forms.CharField(max_length=150, required=False, widget=forms.TextInput(attrs=INPUT))
    role = forms.ChoiceField(widget=forms.Select(attrs=INPUT))
    sections = SectionsField()
    is_active = forms.BooleanField(
        label="Active", required=False, help_text="Inactive accounts cannot sign in anywhere."
    )

    def __init__(self, *args, actor, target, current_sections, **kwargs):
        from .permissions import role_of

        initial = {
            "email": target.email or "",
            "first_name": target.first_name,
            "last_name": target.last_name,
            "role": role_of(target),
            "sections": list(current_sections),
            "is_active": target.is_active,
        }
        super().__init__(*args, initial=initial, **kwargs)
        self.target = target
        self.fields["role"].choices = _role_choices(actor, include_student=True)
        if target.pk == actor.pk:
            # Nobody switches off their own account; a super admin cannot step
            # down by themselves either. Disabled fields keep their initial value.
            self.fields["is_active"].disabled = True
            if target.is_superuser:
                self.fields["role"].disabled = True

    def clean_email(self):
        email = get_user_model().objects.normalize_email(self.cleaned_data["email"]).lower()
        if _email_taken(email, exclude=self.target):
            raise forms.ValidationError("Another account already uses this email.")
        return email


class DeleteForm(forms.Form):
    confirm = forms.CharField(
        label="Type the email to confirm",
        widget=forms.TextInput(attrs={**INPUT, "autocomplete": "off"}),
    )

    def __init__(self, *args, target, **kwargs):
        super().__init__(*args, **kwargs)
        self.target = target

    def clean_confirm(self):
        value = self.cleaned_data["confirm"].strip().lower()
        if value != (self.target.email or str(self.target)).lower():
            raise forms.ValidationError("The email does not match.")
        return value


class ProfileForm(forms.Form):
    first_name = forms.CharField(
        max_length=150, required=False, widget=forms.TextInput(attrs=INPUT)
    )
    last_name = forms.CharField(max_length=150, required=False, widget=forms.TextInput(attrs=INPUT))


def style_password_form(form):
    for field in form.fields.values():
        field.widget.attrs.update(INPUT)
    return form
