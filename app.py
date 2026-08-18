import os
import re
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, session, jsonify, flash
from flask_socketio import SocketIO, emit, join_room, leave_room
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func, or_, and_, text
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-change-this-secret")

# Render provides DATABASE_URL. Locally, SQLite is used automatically so the project
# remains easy to run without a PostgreSQL server.
database_url = os.environ.get("DATABASE_URL")
# Render web services have an ephemeral filesystem. Never silently fall back to
# SQLite in production, otherwise users can appear to register/chat successfully
# while all data disappears after a restart or redeploy.
if not database_url:
    if os.environ.get("RENDER") == "true":
        raise RuntimeError("DATABASE_URL is required on Render. Connect this service to a Render Postgres database.")
    database_url = "sqlite:///chitchat.db"
if database_url.startswith("postgres://"):
    database_url = "postgresql+psycopg://" + database_url[len("postgres://"):]
elif database_url.startswith("postgresql://"):
    database_url = "postgresql+psycopg://" + database_url[len("postgresql://"):]

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
    "pool_recycle": 280,
}

db = SQLAlchemy(app)
socketio = SocketIO(
    app,
    cors_allowed_origins="*",
    async_mode="threading",
    logger=False,
    engineio_logger=False,
)

# user_id -> number of active sockets in this process.
# Render is configured with one web worker, so this is consistent for the app.
online = {}
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.]{3,20}$")


class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    username = db.Column(db.String(20), nullable=False, unique=True, index=True)
    email = db.Column(db.String(255), nullable=False, unique=True, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    avatar = db.Column(db.String(255), nullable=False, default="🙂")
    status = db.Column(db.String(255), nullable=False, default="Hey! I am using ChitChat.")
    created_at = db.Column(db.DateTime, server_default=text("CURRENT_TIMESTAMP"), nullable=False)


class Conversation(db.Model):
    __tablename__ = "conversations"
    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(10), nullable=False)  # direct / group
    name = db.Column(db.String(50), nullable=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, server_default=text("CURRENT_TIMESTAMP"), nullable=False)


class ConversationMember(db.Model):
    __tablename__ = "conversation_members"
    conversation_id = db.Column(db.Integer, db.ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role = db.Column(db.String(20), nullable=False, default="member")
    joined_at = db.Column(db.DateTime, server_default=text("CURRENT_TIMESTAMP"), nullable=False)


class Message(db.Model):
    __tablename__ = "messages"
    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    sender_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, server_default=text("CURRENT_TIMESTAMP"), nullable=False)


# Useful composite indexes for chat history and membership lookups.
db.Index("ix_messages_conversation_id_id", Message.conversation_id, Message.id)
db.Index("ix_members_user_conversation", ConversationMember.user_id, ConversationMember.conversation_id)


def init_db():
    with app.app_context():
        db.create_all()


def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return fn(*a, **kw)
    return wrapper


def get_user(uid):
    return db.session.get(User, int(uid)) if uid else None


def public_user(user):
    return {
        "id": user.id,
        "name": user.name,
        "username": user.username,
        "email": user.email,
        "avatar": user.avatar,
        "status": user.status,
        "online": bool(online.get(user.id)),
    }


def is_member(cid, uid):
    return db.session.query(ConversationMember).filter_by(
        conversation_id=cid, user_id=uid
    ).first() is not None


def conversation_members(cid):
    rows = (
        db.session.query(User, ConversationMember.role)
        .join(ConversationMember, ConversationMember.user_id == User.id)
        .filter(ConversationMember.conversation_id == cid)
        .order_by(User.name.asc())
        .all()
    )
    result = []
    for user, role in rows:
        item = public_user(user)
        item["role"] = role
        result.append(item)
    return result


def conversation_payload(cid, uid):
    conv = db.session.get(Conversation, cid)
    if not conv:
        return None

    members = conversation_members(cid)
    last = (
        db.session.query(Message, User)
        .join(User, User.id == Message.sender_id)
        .filter(Message.conversation_id == cid)
        .order_by(Message.id.desc())
        .first()
    )

    if conv.kind == "direct":
        other = next((m for m in members if m["id"] != uid), None)
        name = other["name"] if other else "Direct Chat"
        avatar = other["avatar"] if other else "💬"
        username = other["username"] if other else ""
        online_now = bool(other and other["online"])
    else:
        name = conv.name or "Group"
        avatar = "👥"
        username = ""
        online_now = False

    last_payload = None
    if last:
        message, sender = last
        last_payload = {
            "id": message.id,
            "body": message.body,
            "created_at": message.created_at.isoformat() if message.created_at else None,
            "sender_id": message.sender_id,
            "sender_name": sender.name,
            "sender_username": sender.username,
        }

    return {
        "id": conv.id,
        "kind": conv.kind,
        "name": name,
        "username": username,
        "avatar": avatar,
        "online": online_now,
        "members": members,
        "last": last_payload,
        "owner_id": conv.owner_id,
    }


def emit_presence(uid, is_online):
    socketio.emit("presence", {"user_id": uid, "online": is_online})


@app.route("/")
def index():
    return redirect(url_for("chat" if session.get("user_id") else "login"))


@app.route("/health")
def health():
    try:
        db.session.execute(text("SELECT 1"))
        db_type = "postgresql" if "postgresql" in app.config["SQLALCHEMY_DATABASE_URI"] else "sqlite"
        return jsonify({"status": "ok", "database": "connected", "database_type": db_type})
    except Exception:
        db.session.rollback()
        return jsonify({"status": "error", "database": "unavailable"}), 503


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("chat"))
    if request.method == "POST":
        identity = request.form.get("identity", "").strip().lower().lstrip("@")
        password = request.form.get("password", "")
        user = (
            User.query.filter(or_(func.lower(User.email) == identity, func.lower(User.username) == identity))
            .first()
        )
        if user and check_password_hash(user.password_hash, password):
            session.clear()
            session["user_id"] = user.id
            session["user_name"] = user.name
            session["user_username"] = user.username
            session["user_email"] = user.email
            return redirect(url_for("chat"))
        flash("Invalid username/email or password.", "error")
    return render_template("auth.html", mode="login")


@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_id"):
        return redirect(url_for("chat"))
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        username = request.form.get("username", "").strip().lower().lstrip("@")
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")

        if not name or not email or not username or len(password) < 6:
            flash("Fill all fields. Password must be 6+ characters.", "error")
        elif not USERNAME_RE.fullmatch(username):
            flash("Username must be 3–20 characters: letters, numbers, _ or . only.", "error")
        elif password != confirm:
            flash("Passwords do not match.", "error")
        else:
            try:
                user = User(
                    name=name,
                    username=username,
                    email=email,
                    password_hash=generate_password_hash(password),
                )
                db.session.add(user)
                db.session.commit()
                session.clear()
                session["user_id"] = user.id
                session["user_name"] = user.name
                session["user_username"] = user.username
                session["user_email"] = user.email
                return redirect(url_for("chat"))
            except IntegrityError:
                db.session.rollback()
                username_taken = User.query.filter(func.lower(User.username) == username).first()
                flash("Username already taken." if username_taken else "Email already registered.", "error")
    return render_template("auth.html", mode="register")


@app.route("/logout")
def logout():
    uid = session.get("user_id")
    if uid and online.get(uid):
        online.pop(uid, None)
        emit_presence(uid, False)
    session.clear()
    return redirect(url_for("login"))


@app.route("/chat")
@login_required
def chat():
    return render_template("chat.html")


@app.route("/api/me")
@login_required
def me():
    user = get_user(session["user_id"])
    return jsonify(public_user(user))


@app.route("/api/users")
@login_required
def users():
    q = request.args.get("q", "").strip().lstrip("@")
    query = User.query.filter(User.id != session["user_id"])
    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(
                User.username.ilike(like),
                User.name.ilike(like),
                User.email.ilike(like),
            )
        )
    rows = query.order_by(User.username.asc()).limit(100).all()
    return jsonify([public_user(user) for user in rows])


@app.route("/api/conversations")
@login_required
def conversations():
    uid = session["user_id"]
    memberships = ConversationMember.query.filter_by(user_id=uid).all()
    payloads = [conversation_payload(m.conversation_id, uid) for m in memberships]
    payloads = [p for p in payloads if p]
    payloads.sort(key=lambda p: (p["last"] is None, p["last"]["id"] if p["last"] else 0), reverse=True)
    return jsonify(payloads)


@app.post("/api/direct")
@login_required
def direct():
    try:
        other_id = int((request.json or {}).get("user_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid user"}), 400

    uid = session["user_id"]
    if other_id == uid:
        return jsonify({"error": "You cannot chat with yourself"}), 400
    if not get_user(other_id):
        return jsonify({"error": "User not found"}), 404

    # A direct conversation is uniquely identified by its two members.
    mine = db.session.query(ConversationMember.conversation_id).filter_by(user_id=uid).subquery()
    old = (
        db.session.query(ConversationMember.conversation_id)
        .join(Conversation, Conversation.id == ConversationMember.conversation_id)
        .filter(
            ConversationMember.user_id == other_id,
            Conversation.kind == "direct",
            Conversation.id.in_(mine),
        )
        .first()
    )

    if old:
        cid = old[0]
    else:
        conv = Conversation(kind="direct", owner_id=uid)
        db.session.add(conv)
        db.session.flush()
        db.session.add_all([
            ConversationMember(conversation_id=conv.id, user_id=uid, role="member"),
            ConversationMember(conversation_id=conv.id, user_id=other_id, role="member"),
        ])
        db.session.commit()
        cid = conv.id

    payload = conversation_payload(cid, uid)
    socketio.emit(
        "conversation_available",
        {"conversation": payload, "conversation_id": cid},
        room=f"user:{other_id}",
    )
    return jsonify(payload)


@app.post("/api/groups")
@login_required
def create_group():
    data = request.json or {}
    name = (data.get("name") or "").strip()
    members = data.get("members") or []
    if not name:
        return jsonify({"error": "Group name required"}), 400
    if len(name) > 50:
        return jsonify({"error": "Group name is too long"}), 400

    uid = session["user_id"]
    ids = {uid}
    for raw_id in members:
        try:
            member_id = int(raw_id)
            if member_id != uid and get_user(member_id):
                ids.add(member_id)
        except (TypeError, ValueError):
            continue

    conv = Conversation(kind="group", name=name, owner_id=uid)
    db.session.add(conv)
    db.session.flush()
    for member_id in ids:
        db.session.add(
            ConversationMember(
                conversation_id=conv.id,
                user_id=member_id,
                role="admin" if member_id == uid else "member",
            )
        )
    db.session.commit()

    payload = conversation_payload(conv.id, uid)
    for member_id in ids:
        if member_id != uid:
            socketio.emit(
                "conversation_available",
                {"conversation": payload, "conversation_id": conv.id},
                room=f"user:{member_id}",
            )
    return jsonify(payload)


@app.get("/api/conversations/<int:cid>/messages")
@login_required
def messages(cid):
    uid = session["user_id"]
    if not is_member(cid, uid):
        return jsonify({"error": "Forbidden"}), 403

    rows = (
        db.session.query(Message, User)
        .join(User, User.id == Message.sender_id)
        .filter(Message.conversation_id == cid)
        .order_by(Message.id.asc())
        .limit(300)
        .all()
    )
    result = []
    for message, sender in rows:
        result.append({
            "id": message.id,
            "conversation_id": message.conversation_id,
            "body": message.body,
            "created_at": message.created_at.isoformat() if message.created_at else None,
            "sender_id": message.sender_id,
            "sender_name": sender.name,
            "sender_username": sender.username,
            "avatar": sender.avatar,
        })
    return jsonify(result)


@app.post("/api/conversations/<int:cid>/members")
@login_required
def add_members(cid):
    uid = session["user_id"]
    if not is_member(cid, uid):
        return jsonify({"error": "Forbidden"}), 403

    conv = db.session.get(Conversation, cid)
    if not conv:
        return jsonify({"error": "Conversation not found"}), 404
    if conv.kind != "group" or conv.owner_id != uid:
        return jsonify({"error": "Only group owner can add members"}), 403

    for raw_id in (request.json or {}).get("members", []):
        try:
            member_id = int(raw_id)
            if get_user(member_id):
                exists = ConversationMember.query.filter_by(
                    conversation_id=cid, user_id=member_id
                ).first()
                if not exists:
                    db.session.add(ConversationMember(conversation_id=cid, user_id=member_id))
        except (TypeError, ValueError):
            continue
    db.session.commit()

    payload = conversation_payload(cid, uid)
    socketio.emit("conversation_updated", payload, room=f"conv:{cid}")
    return jsonify(payload)


@socketio.on("connect")
def on_connect():
    uid = session.get("user_id")
    if not uid or not get_user(uid):
        return
    join_room(f"user:{uid}")
    online[uid] = online.get(uid, 0) + 1
    emit_presence(uid, True)


@socketio.on("disconnect")
def on_disconnect():
    uid = session.get("user_id")
    if not uid:
        return
    online[uid] = max(0, online.get(uid, 1) - 1)
    if online[uid] == 0:
        online.pop(uid, None)
        emit_presence(uid, False)


@socketio.on("join_conversation")
def join_conversation(data):
    try:
        cid = int(data["conversation_id"])
    except (KeyError, TypeError, ValueError):
        return
    uid = session.get("user_id")
    if uid and is_member(cid, uid):
        join_room(f"conv:{cid}")


@socketio.on("leave_conversation")
def leave_conversation(data):
    try:
        leave_room(f"conv:{int(data['conversation_id'])}")
    except (KeyError, TypeError, ValueError):
        pass


@socketio.on("send_message")
def send_message(data):
    uid = session.get("user_id")
    if not uid:
        return
    try:
        cid = int(data.get("conversation_id"))
    except (TypeError, ValueError):
        return

    body = (data.get("body") or "").strip()
    if not body or len(body) > 4000 or not is_member(cid, uid):
        return

    message = Message(conversation_id=cid, sender_id=uid, body=body)
    db.session.add(message)
    db.session.commit()
    sender = get_user(uid)
    payload = {
        "id": message.id,
        "conversation_id": cid,
        "body": message.body,
        "created_at": message.created_at.isoformat() if message.created_at else None,
        "sender_id": uid,
        "sender_name": sender.name,
        "sender_username": sender.username,
        "avatar": sender.avatar,
    }
    emit("new_message", payload, room=f"conv:{cid}")


@socketio.on("typing")
def typing(data):
    uid = session.get("user_id")
    try:
        cid = int(data["conversation_id"])
    except (KeyError, TypeError, ValueError):
        return
    if uid and is_member(cid, uid):
        emit(
            "typing",
            {"user_id": uid, "name": session.get("user_name"), "typing": bool(data.get("typing"))},
            room=f"conv:{cid}",
            include_self=False,
        )


# Create tables when the app boots. With PostgreSQL this creates the persistent
# schema inside the Render-managed database; with SQLite it creates chitchat.db locally.
with app.app_context():
    init_db()


if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
