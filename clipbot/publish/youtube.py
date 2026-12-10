"""Subida directa a YouTube con la API oficial (archivo original, sin recompresión intermedia)."""
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.force-ssl"]


def _client(k):
    creds = Credentials(None, refresh_token=k["refresh_token"], client_id=k["client_id"],
                        client_secret=k["client_secret"], token_uri="https://oauth2.googleapis.com/token",
                        scopes=SCOPES)
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _clean(s, limit):
    """YouTube rechaza '<' y '>' en título/descripción ("invalidDescription") y textos demasiado largos."""
    return (s or "").replace("<", "‹").replace(">", "›").strip()[:limit]


def upload(keys, path, title, description, tags, thumb=None, first_comment=None, lang="es", publish_at=None,
           long_form=False, notes=None):
    """Sube un video. publish_at (ISO UTC) lo deja privado y programado. notes (lista) recibe avisos."""
    title, description = _clean(title, 100), _clean(description, 4800)
    tags = [_clean(t, 30) for t in tags if t]
    yt = _client(keys)
    body = {"snippet": {"title": title[:100], "description": description, "tags": tags, "categoryId": "20",
                        "defaultLanguage": lang, "defaultAudioLanguage": lang},
            "status": {"privacyStatus": "private" if publish_at else "public", "selfDeclaredMadeForKids": False}}
    if publish_at:
        body["status"]["publishAt"] = publish_at
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(path, chunksize=8 * 1024 * 1024, resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid = resp["id"]
    if thumb:
        try:
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(thumb)).execute()
        except Exception as e:  # los Shorts a veces no la aceptan; en largos exige canal verificado por teléfono
            if notes is not None:
                notes.append(f"miniatura no aceptada: {str(e)[:160]}")
    if first_comment:
        try:
            yt.commentThreads().insert(part="snippet", body={"snippet": {"videoId": vid, "topLevelComment": {
                "snippet": {"textOriginal": first_comment}}}}).execute()
        except Exception:
            pass
    return ("https://youtube.com/watch?v=" if long_form else "https://youtube.com/shorts/") + vid
