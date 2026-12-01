from django.apps import AppConfig


class SchoolsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'schools'

    def ready(self):
        from .relationship_guards import register_school_relationship_guards

        register_school_relationship_guards()
