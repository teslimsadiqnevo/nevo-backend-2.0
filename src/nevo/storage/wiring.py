from nevo.audio.config import AudioSettings
from nevo.storage.media import LessonMediaService
from nevo.storage.supabase import SupabaseStorage


def build_supabase_storage(settings: AudioSettings | None = None) -> SupabaseStorage:
    resolved = settings or AudioSettings()
    key = resolved.supabase_service_role_key
    return SupabaseStorage(
        base_url=str(resolved.supabase_url) if resolved.supabase_url else None,
        service_role_key=key.get_secret_value() if key else None,
        bucket=resolved.supabase_storage_bucket,
        public=resolved.supabase_storage_public,
        signed_url_ttl_seconds=resolved.supabase_signed_url_ttl_seconds,
    )


def build_consent_storage(settings: AudioSettings | None = None) -> SupabaseStorage | None:
    """Where photographs of signed consent forms are kept, or None.

    A form carries a parent's name and signature, so it never goes in a public
    bucket: anyone holding the path could open it. It goes in
    CONSENT_STORAGE_BUCKET, a private bucket of its own. With none named, it
    shares the media bucket only when that bucket is private; otherwise there is
    nowhere to keep it and None says so, and the consent is recorded without
    the photograph.
    """

    resolved = settings or AudioSettings()
    bucket = resolved.consent_storage_bucket
    if not bucket:
        if resolved.supabase_storage_public:
            return None
        bucket = resolved.supabase_storage_bucket
    key = resolved.supabase_service_role_key
    return SupabaseStorage(
        base_url=str(resolved.supabase_url) if resolved.supabase_url else None,
        service_role_key=key.get_secret_value() if key else None,
        bucket=bucket,
        public=False,
        signed_url_ttl_seconds=resolved.supabase_signed_url_ttl_seconds,
    )


def build_lesson_media_service(settings: AudioSettings | None = None) -> LessonMediaService:
    return LessonMediaService(build_supabase_storage(settings))
