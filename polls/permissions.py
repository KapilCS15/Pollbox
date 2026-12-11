from rest_framework.permissions import BasePermission


class IsOwner(BasePermission):
    """Only the user who created a poll may change or delete it."""

    message = "Only the person who created this poll can do that."

    def has_object_permission(self, request, view, obj):
        return obj.created_by_id == request.user.id
