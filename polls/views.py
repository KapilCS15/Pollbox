from django.contrib.auth import authenticate
from django.db import IntegrityError, transaction
from django.db.models import Count, IntegerField, OuterRef, Prefetch, Subquery, Value
from rest_framework import status, viewsets
from rest_framework.authtoken.models import Token
from rest_framework.decorators import action
from rest_framework.exceptions import NotAuthenticated, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .models import Choice, Poll, Vote
from .permissions import IsOwner
from .serializers import (
    LoginSerializer,
    PollCreateSerializer,
    PollSerializer,
    PollUpdateSerializer,
    RegisterSerializer,
)


def bad_request(message):
    return ValidationError({"detail": message})


def token_response(user, http_status=status.HTTP_200_OK):
    token, _ = Token.objects.get_or_create(user=user)
    return Response({"token": token.key, "user": {"id": user.id, "username": user.username}}, status=http_status)


# --- accounts -------------------------------------------------------------------
class AuthView(APIView):
    # No authentication here: a stale token in the browser must not block logging in again.
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"


class RegisterView(AuthView):
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return token_response(serializer.save(), status.HTTP_201_CREATED)


class LoginView(AuthView):
    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(request=request, **serializer.validated_data)
        if user is None:
            raise bad_request("Incorrect username or password.")
        return token_response(user)


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        request.auth.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({"id": request.user.id, "username": request.user.username})


# --- polls -----------------------------------------------------------------------
class PollViewSet(viewsets.ModelViewSet):
    """List/read are public. Creating and voting need a login. Only the owner can close or delete."""

    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_permissions(self):
        if self.action in ("list", "retrieve", "results"):
            return [AllowAny()]
        if self.action in ("partial_update", "destroy"):
            return [IsAuthenticated(), IsOwner()]
        return [IsAuthenticated()]

    def get_serializer_class(self):
        return {"create": PollCreateSerializer, "partial_update": PollUpdateSerializer}.get(
            self.action, PollSerializer
        )

    def get_queryset(self):
        user = self.request.user
        if user.is_authenticated:
            my_choice = Subquery(Vote.objects.filter(poll=OuterRef("pk"), user=user).values("choice_id")[:1])
        else:
            my_choice = Value(None, output_field=IntegerField())

        # Two queries total for any list: polls (with counts) + all their choices (with counts).
        qs = (
            Poll.objects.select_related("created_by")
            .annotate(total_votes=Count("votes"), my_choice=my_choice)
            # Explicit: Django ignores Meta.ordering on queries that aggregate (GROUP BY).
            .order_by("-created_at", "-id")
            .prefetch_related(Prefetch("choices", queryset=Choice.objects.annotate(vote_count=Count("votes"))))
        )

        if self.action == "list":
            params = self.request.query_params
            if params.get("mine") in ("1", "true"):
                if not user.is_authenticated:
                    raise NotAuthenticated()
                qs = qs.filter(created_by=user)
            if params.get("search"):
                qs = qs.filter(question__icontains=params["search"].strip())
        return qs

    def _serialize(self, pk):
        poll = self.get_queryset().get(pk=pk)
        return PollSerializer(poll, context=self.get_serializer_context()).data

    def create(self, request, *args, **kwargs):
        serializer = PollCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            poll = Poll.objects.create(question=serializer.validated_data["question"], created_by=request.user)
            Choice.objects.bulk_create([Choice(poll=poll, text=t) for t in serializer.validated_data["choices"]])
        return Response(self._serialize(poll.pk), status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        poll = self.get_object()  # also runs the owner check
        serializer = PollUpdateSerializer(poll, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(self._serialize(poll.pk))

    @action(detail=True, methods=["post"])
    def vote(self, request, pk=None):
        poll = self.get_object()
        if not poll.is_open:
            raise bad_request("This poll is closed.")

        data = request.data if hasattr(request.data, "get") else {}
        try:
            choice_id = int(data.get("choice"))
        except (TypeError, ValueError):
            raise ValidationError({"choice": "Pick one of the choices."})
        choice = Choice.objects.filter(pk=choice_id, poll=poll).first()
        if choice is None:
            raise ValidationError({"choice": "That choice doesn't belong to this poll."})

        try:
            with transaction.atomic():
                Vote.objects.create(poll=poll, choice=choice, user=request.user)
        except IntegrityError:
            # The unique constraint fired: this user already voted (even if two requests raced).
            raise bad_request("You have already voted in this poll.")
        return Response(self._serialize(poll.pk), status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def results(self, request, pk=None):
        data = PollSerializer(self.get_object(), context=self.get_serializer_context()).data
        choices = sorted(data["choices"], key=lambda c: (-c["votes"], c["id"]))
        top = choices[0]["votes"] if choices else 0
        return Response(
            {
                "id": data["id"],
                "question": data["question"],
                "is_open": data["is_open"],
                "total_votes": data["total_votes"],
                "my_choice": data["my_choice"],
                "leading": [c["id"] for c in choices if top and c["votes"] == top],
                "choices": choices,
            }
        )
