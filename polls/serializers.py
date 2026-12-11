from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from .models import Choice, Poll

User = get_user_model()

MIN_CHOICES, MAX_CHOICES = 2, 6


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, style={"input_type": "password"})

    class Meta:
        model = User
        fields = ["username", "password"]

    def validate(self, attrs):
        # Run Django's password rules (length, not too common, not all digits, not like the username).
        try:
            validate_password(attrs["password"], user=User(username=attrs["username"]))
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)})
        return attrs

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(style={"input_type": "password"})


class ChoiceSerializer(serializers.ModelSerializer):
    votes = serializers.SerializerMethodField()
    percent = serializers.SerializerMethodField()

    class Meta:
        model = Choice
        fields = ["id", "text", "votes", "percent"]

    def get_votes(self, obj) -> int:
        return obj.vote_count  # annotated in the view's queryset

    def get_percent(self, obj) -> float:
        total = self.context.get("total_votes", 0)
        return round(100 * obj.vote_count / total, 1) if total else 0.0


class PollSerializer(serializers.ModelSerializer):
    """Read shape: a poll with its choices, vote counts and the caller's own vote."""

    created_by = serializers.CharField(source="created_by.username")
    total_votes = serializers.IntegerField()
    my_choice = serializers.IntegerField(allow_null=True)
    is_owner = serializers.SerializerMethodField()
    choices = serializers.SerializerMethodField()

    class Meta:
        model = Poll
        fields = [
            "id", "question", "created_by", "created_at", "is_open",
            "total_votes", "my_choice", "is_owner", "choices",
        ]

    def get_is_owner(self, obj) -> bool:
        request = self.context.get("request")
        return bool(request and request.user.is_authenticated and obj.created_by_id == request.user.id)

    def get_choices(self, obj):
        context = {**self.context, "total_votes": obj.total_votes}
        return ChoiceSerializer(obj.choices.all(), many=True, context=context).data


class PollCreateSerializer(serializers.Serializer):
    question = serializers.CharField(max_length=200)
    choices = serializers.ListField(
        child=serializers.CharField(max_length=100), min_length=MIN_CHOICES, max_length=MAX_CHOICES
    )

    def validate_question(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Enter a question.")
        return value

    def validate_choices(self, values):
        cleaned = [v.strip() for v in values]
        if any(not v for v in cleaned):
            raise serializers.ValidationError("Choices can't be blank.")
        if len({v.casefold() for v in cleaned}) != len(cleaned):
            raise serializers.ValidationError("Each choice must be different.")
        return cleaned


class PollUpdateSerializer(serializers.ModelSerializer):
    """Only the open/closed state can be changed after a poll is created."""

    class Meta:
        model = Poll
        fields = ["is_open"]
