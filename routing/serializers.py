from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    """Validates the two inputs. Works for both ?query=params and a JSON body."""

    start = serializers.CharField(max_length=200, trim_whitespace=True)
    finish = serializers.CharField(max_length=200, trim_whitespace=True)

    def validate(self, attrs):
        if attrs["start"].lower() == attrs["finish"].lower():
            raise serializers.ValidationError("start and finish must be different locations.")
        return attrs
