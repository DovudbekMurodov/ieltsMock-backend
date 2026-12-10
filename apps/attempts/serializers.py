from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers


class StartAttemptSerializer(serializers.Serializer):
    testId = serializers.SlugField()


class AnswerEntrySerializer(serializers.Serializer):
    questionId = serializers.IntegerField()
    value = serializers.CharField(allow_blank=True, required=False, max_length=2000)
    optionId = serializers.IntegerField(required=False, allow_null=True)
    timeSpentMs = serializers.IntegerField(required=False, allow_null=True, min_value=0)


class SaveAnswersSerializer(serializers.Serializer):
    answers = AnswerEntrySerializer(many=True)


class SavedAnswerSerializer(serializers.Serializer):
    questionId = serializers.IntegerField()
    value = serializers.CharField(allow_blank=True)
    optionId = serializers.IntegerField(allow_null=True)


class AttemptSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    token = serializers.UUIDField()
    testId = serializers.SlugField(source="test.slug")
    skill = serializers.CharField(source="test.skill")
    status = serializers.CharField()
    startedAt = serializers.DateTimeField(source="started_at")
    expiresAt = serializers.DateTimeField(source="expires_at")
    secondsRemaining = serializers.IntegerField(source="seconds_remaining")
    # Reading may run into overtime until this moment; the timer counts below
    # zero towards it.
    closesAt = serializers.SerializerMethodField()
    # Answers already saved, so a reload mid-test shows them again instead of
    # a blank paper that looks like lost work.
    answers = serializers.SerializerMethodField()

    @extend_schema_field(serializers.DateTimeField())
    def get_closesAt(self, attempt):
        from .services import hard_deadline

        return serializers.DateTimeField().to_representation(hard_deadline(attempt))

    @extend_schema_field(SavedAnswerSerializer(many=True))
    def get_answers(self, attempt):
        return [
            {
                "questionId": a.question_id,
                "value": a.raw_value,
                "optionId": a.selected_option_id,
            }
            for a in attempt.answers.all()
        ]


class AttemptResultSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    status = serializers.CharField()
    rawScore = serializers.IntegerField(source="raw_score")
    rawTotal = serializers.IntegerField(source="raw_total")
    percent = serializers.DecimalField(max_digits=5, decimal_places=2)
    durationSeconds = serializers.IntegerField(source="duration_seconds")


class ClaimSerializer(serializers.Serializer):
    claimed = serializers.IntegerField()
