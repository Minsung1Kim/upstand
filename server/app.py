import os
import json
import time
import threading
import traceback
import statistics
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps
from collections import defaultdict, Counter


# Flask imports
from flask import Flask, jsonify, request, session, send_from_directory, current_app, make_response
from flask_cors import CORS
from flask_socketio import SocketIO, emit, join_room, leave_room, disconnect

# Firebase imports
import firebase_admin
from google.cloud.firestore_v1.base_query import FieldFilter
from firebase_admin import credentials, firestore, auth

# Third-party imports
from dotenv import load_dotenv
import openai

# Load environment variables
load_dotenv()

# Initialize Flask app
app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', secrets.token_hex(32))

allowed_origins = [
    origin.strip() for origin in os.getenv('ALLOWED_ORIGINS', 'http://localhost:3000').split(',')
    if origin.strip()
]

CORS(app, 
     origins=allowed_origins,
     methods=['GET', 'POST', 'PUT', 'DELETE', 'OPTIONS'],
     allow_headers=['Content-Type', 'Authorization', 'X-Company-ID', 'Access-Control-Allow-Origin'],
     supports_credentials=True,
     expose_headers=['Content-Type', 'Authorization'],
     max_age=3600)

socketio = SocketIO(app,
                   cors_allowed_origins=allowed_origins,
                   logger=False,
                   engineio_logger=False,
                   ping_timeout=60,
                   ping_interval=25,
                   async_mode='threading',
                   transports=['websocket', 'polling'])

# Initialize global database variable
db = None

# --- Sprint helpers ---
def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _date(y, m, d):
    return datetime(y, m, d)

def _date_range(start: datetime, end: datetime):
    cur = start
    while cur <= end:
        yield cur
        cur += timedelta(days=1)

def get_company_id():
    company_id = request.headers.get('X-Company-ID')
    if not company_id:
        return jsonify({'error': 'Company ID required'}), 400
    return company_id

@app.before_request
def handle_preflight():
    if request.method == "OPTIONS":
        try:
            response = make_response('', 200)
            origin = request.headers.get('Origin')
            if origin in allowed_origins:
                response.headers.add("Access-Control-Allow-Origin", origin)
            response.headers.add('Access-Control-Allow-Headers', "Content-Type,Authorization,X-Company-ID")
            response.headers.add('Access-Control-Allow-Methods', "GET,PUT,POST,DELETE,OPTIONS")
            response.headers.add('Access-Control-Allow-Credentials', "true")
            response.headers.add('Access-Control-Max-Age', "3600")
            return response
        except Exception as e:
            print(f"OPTIONS handler error: {e}")
            return make_response('', 500)

# Initialize Firebase Admin SDK first
firebase_key = os.getenv('FIREBASE_SERVICE_ACCOUNT_KEY')
if firebase_key:
    try:
        if firebase_key.startswith('{'):
            firebase_config = json.loads(firebase_key)
            cred = credentials.Certificate(firebase_config)
        else:
            cred = credentials.Certificate(firebase_key)
        firebase_admin.initialize_app(cred)
        print("✅ Firebase Admin SDK initialized successfully")
    except Exception as e:
        print(f"❌ Firebase Admin SDK initialization error: {e}")

elif (os.getenv('GCLOUD_PROJECT', '').startswith('demo-')
      and os.getenv('FIRESTORE_EMULATOR_HOST', '').startswith('127.0.0.1:')
      and os.getenv('FIREBASE_AUTH_EMULATOR_HOST', '').startswith('127.0.0.1:')):
    from google.auth.credentials import AnonymousCredentials
    class EmulatorCredentials(credentials.Base):
        def get_credential(self):
            return AnonymousCredentials()
    firebase_admin.initialize_app(EmulatorCredentials(), {'projectId': os.environ['GCLOUD_PROJECT']})

# Initialize Firestore
try:
    firebase_admin.get_app()
except ValueError:
    db = None
else:
    db = firestore.client()

# Initialize OpenAI
def ai_enabled():
    return os.getenv('ENABLE_TEAM_AI', '').lower() == 'true' and bool(os.getenv('OPENAI_API_KEY'))

def track_user_action(action, metadata=None, team_id=None):
    """Track user actions for analytics"""
    try:
        if not db:
            return
            
        # Get user info from request context
        user_id = getattr(request, 'user_id', 'anonymous')
        company_id = getattr(request, 'company_id', 'default')
        
        analytics_data = {
            'user_id': user_id,
            'company_id': company_id,
            'team_id': team_id,
            'action': action,
            'timestamp': utc_now().isoformat(),

        }
        
        # Store in Firestore
        db.collection('user_analytics').add(analytics_data)
        

        
    except Exception as e:
        print(f"Error tracking user action: {str(e)}")
        # Don't fail the main request if analytics fails

def read_record(collection, record_id):
    if not isinstance(record_id, str) or not record_id or '/' in record_id:
        return {}
    return db.collection(collection).document(record_id).get().to_dict() or {}


def authorize_workspace():
    if db is None:
        return jsonify({'error': 'Database unavailable'}), 503
    if request.endpoint in ('list_companies', 'create_company', 'join_company'):
        return
    company_id = request.company_id
    uid = request.user_id
    if request.endpoint in ('create_team', 'available_teams', 'join_team'):
        if uid not in read_record('companies', company_id).get('members', []):
            return jsonify({'error': 'Company membership required'}), 403
        return
    if request.endpoint == 'get_teams':
        # The list query filters by both company and authenticated member.
        return
    route = request.view_args or {}
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({'error': 'Expected a JSON object'}), 400
    if 'task_id' in route:
        task = read_record('tasks', route['task_id'])
        request.task_collection = 'tasks'
        if not task:
            task = read_record('sprint_tasks', route['task_id'])
            request.task_collection = 'sprint_tasks'
        sprint_id = task.get('sprint_id')
        sprint = read_record('sprints', sprint_id)
        team_id = sprint.get('team_id')
    elif 'sprint_id' in route or request.endpoint == 'save_task':
        sprint_id = route.get('sprint_id') or body.get('sprint_id')
        sprint = read_record('sprints', sprint_id)
        team_id = sprint.get('team_id')
    elif 'blocker_id' in route:
        blocker_id = route['blocker_id']
        if request.endpoint in ('resolve_standup_blocker', 'escalate_legacy_blocker'):
            team_id = read_record('standups', blocker_id.split('_')[0]).get('team_id')
        else:
            team_id = read_record('blockers', blocker_id).get('team_id')
    else:
        team_id = route.get('team_id') or (request.args.get('team_id') if request.method == 'GET' else body.get('team_id'))
    team = read_record('teams', team_id)
    if team.get('company_id') != company_id or uid not in team.get('members', []):
        return jsonify({'error': 'Team membership required'}), 403
    if request.endpoint == 'save_task' and sprint.get('status') == 'completed':
        return jsonify(error='Completed sprint tasks are read-only'), 409
    if request.endpoint == 'save_task' and request.method != 'DELETE':
        if ('status' in body and body['status'] not in ('todo', 'in_progress', 'done')) or (
            'estimate' in body and (type(body['estimate']) is not int or not 0 <= body['estimate'] <= 1000)
        ) or ('title' in body and (not isinstance(body['title'], str) or not body['title'].strip())):
            return jsonify(error='Invalid task title, status or estimate'), 400
    if request.endpoint in ('create_sprint', 'change_sprint', 'start_sprint', 'complete_sprint') or (request.endpoint == 'save_task' and request.method == 'DELETE'):
        if uid != team.get('owner_id') and team.get('member_roles', {}).get(uid) not in ('MANAGER', 'OWNER'):
            return jsonify(error='Team manager access required'), 403
    if request.endpoint in ('update_member_role', 'update_team_member_role'):
        target = route.get('member_id') or body.get('member_id')
        if uid != team.get('owner_id') or target == uid or target not in team['members']:
            return jsonify({'error': 'Only the owner can change another member’s role'}), 403
        if body.get('role') not in ('MANAGER', 'DEVELOPER'):
            return jsonify({'error': 'Invalid team role'}), 400
    if request.endpoint == 'add_team_member':
        role = body.get('role', 'DEVELOPER')
        if role not in ('MANAGER', 'DEVELOPER') or (role == 'MANAGER' and uid != team.get('owner_id')):
            return jsonify({'error': 'Role assignment denied'}), 403


def require_auth(f):
    """Authentication decorator for protected routes"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        id_token = request.headers.get('Authorization')
        if not id_token:
            return jsonify({'error': 'No authorization token provided'}), 401
        try:
            if id_token.startswith('Bearer '):
                id_token = id_token[7:]
            decoded_token = auth.verify_id_token(id_token)
            request.user_id = decoded_token['uid']
            request.user_name = decoded_token.get('name', '')
            request.user_email = decoded_token.get('email', '')
            request.company_id = request.headers.get('X-Company-ID', 'default')
        except Exception as e:
            return jsonify({'error': 'Invalid authorization token'}), 401
        failure = authorize_workspace()
        if failure is not None:
            return failure
        return f(*args, **kwargs)
    return decorated_function

# Add this enhanced detect_blockers function to your server/app.py
# Replace the existing detect_blockers function with this:

def sentiment_to_score(sentiment):
    if sentiment == 'positive':
        return 1
    elif sentiment == 'negative':
        return -1
    else:
        return 0

def detect_blockers_keyword(text):
    """Basic keyword-based blocker detection (no recursion)"""
    keywords = ['blocker', 'stuck', 'impediment', 'issue', 'problem', 'delay', 'blocked']
    found = [kw for kw in keywords if kw in (text or '').lower()]
    return {
        'has_blockers': bool(found),
        'blockers': [{'keyword': kw, 'context': text, 'severity': 'medium'} for kw in found],
        'severity': 'medium' if found else 'none',
        'blocker_count': len(found)
    }

def detect_blockers(text_or_list):
    """Return a flat list of detected blocker keywords from a string or a list of strings."""
    texts = text_or_list if isinstance(text_or_list, list) else [text_or_list]
    all_keywords = []
    for t in texts:
        try:
            # Reuse the existing keyword detector and collect keyword fields
            result = detect_blockers_keyword(t)
            for b in result.get('blockers', []):
                kw = (b.get('keyword') or '').strip()
                if kw:
                    all_keywords.append(kw)
        except Exception as e:
            app.logger.warning(f"detect_blockers skipped entry: {e}")
    return all_keywords

# ===== Blocker helper utilities =====
def _now_ts():
    return datetime.now(timezone.utc)

def _blocker_doc(team_id, user_id, user_email, text, severity="medium"):
    text = (text or "").strip()
    if not text:
        return None
    return {
        "team_id": team_id,
        "user_id": user_id,
        "user_email": user_email,
        "keyword": text[:120],
        "context": text,
        "severity": severity,
        "status": "active",
        "created_at": _now_ts(),
        "resolved_at": None,
    }

# Add new API endpoints for enhanced blocker management:

@app.route('/api/blockers/<blocker_id>/analyze', methods=['POST'])
@require_auth
def analyze_blocker_with_ai(blocker_id):
    """Analyze a specific blocker with AI"""
    try:
        data = read_record('blockers', blocker_id)
        context = data.get('context', '')
        keyword = data.get('keyword', '')
        
        if not ai_enabled():
            return jsonify({'error': 'AI analysis not available'}), 503
        
        from openai import OpenAI
        client = OpenAI(api_key=os.getenv('OPENAI_API_KEY'))
        
        prompt = f"""
        Analyze this specific blocker and provide actionable insights:
        
        Blocker: "{keyword}"
        Context: "{context}"
        
        Please provide:
        1. A brief analysis of the blocker
        2. 2-3 specific, actionable suggestions to resolve it
        3. Estimated severity (high/medium/low)
        4. Potential impact on the team
        
        Respond in JSON format:
        {{
            "analysis": "brief analysis",
            "suggestions": ["suggestion1", "suggestion2"],
            "severity": "medium",
            "impact": "potential impact description"
        }}
        """
        
        response = client.chat.completions.create(
            model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            messages=[{"role": "user", "content": prompt}],
            max_tokens=300,
            temperature=0.3
        )
        
        ai_result = response.choices[0].message.content.strip()
        
        # Clean and parse response
        if ai_result.startswith('```json'):
            ai_result = ai_result[7:]
        if ai_result.endswith('```'):
            ai_result = ai_result[:-3]
        
        import json
        analysis = json.loads(ai_result)
        
        if (not isinstance(analysis, dict) or not isinstance(analysis.get('analysis'), str)
                or not isinstance(analysis.get('suggestions'), list)
                or not all(isinstance(item, str) for item in analysis['suggestions'])):
            return jsonify(error='AI service returned an invalid analysis'), 502
        db.collection('blockers').document(blocker_id).update({'ai_analysis': analysis.get('analysis', ''), 'ai_suggestions': analysis.get('suggestions', [])})
        
        return jsonify({
            'success': True,
            'analysis': analysis
        })
        
    except Exception as e:
        print(f"Error analyzing blocker with AI: {e}")
        return jsonify({'success': False, 'error': 'Failed to analyze blocker'}), 500

# Update the standup submission to use enhanced AI detection:
# In your existing standup submission route, replace this line:
# blocker_analysis = detect_blockers(blockers_text)
# With:
# blocker_analysis = detect_blockers_with_ai(blockers_text, use_ai=True)

def analyze_sentiment(text):
    """Enhanced sentiment analysis with confidence scores"""
    positive_words = ['good', 'great', 'excellent', 'finished', 'completed', 'success', 'happy', 'excited', 'progress', 
                     'amazing', 'awesome', 'fantastic', 'wonderful', 'perfect', 'brilliant', 'outstanding', 'effective',
                     'smooth', 'easy', 'helpful', 'productive', 'efficient', 'satisfied', 'pleased', 'thrilled', 'love',
                     'enjoy', 'accomplished', 'achieved', 'delivered', 'resolved', 'fixed', 'improved', 'optimized']
    
    negative_words = ['bad', 'terrible', 'stuck', 'blocked', 'failed', 'problem', 'frustrated', 'delayed', 'difficult',
                     'sad', 'stupid', 'awful', 'horrible', 'disappointing', 'annoying', 'annoyed', 'angry', 'upset',
                     'worried', 'concerned', 'stressed', 'overwhelmed', 'confused', 'lost', 'struggling', 'issues',
                     'broken', 'bugs', 'errors', 'challenges', 'obstacles', 'setbacks', 'roadblocks', 'impediments',
                     'slow', 'sluggish', 'inefficient', 'waste', 'wasted', 'useless', 'pointless', 'meaningless',
                     'disaster', 'mess', 'chaos', 'nightmare', 'crash', 'fail', 'failure', 'wrong', 'incorrect',
                     'hate', 'dislike', 'regret', 'mistake', 'error', 'fault', 'blame', 'critical', 'urgent', 'crisis']
    
    neutral_words = ['working', 'continuing', 'planned', 'meeting', 'discussing', 'reviewing', 'analyzing', 'testing',
                    'developing', 'coding', 'implementing', 'designing', 'researching', 'investigating', 'exploring',
                    'considering', 'evaluating', 'assessing', 'monitoring', 'tracking', 'updating', 'preparing']
    
    if not text:
        return {'sentiment': 'neutral', 'confidence': 0.0, 'explanation': 'No text provided'}
    
    text_lower = text.lower()
    words = text_lower.split()
    
    positive_count = sum(1 for word in words if word in positive_words)
    negative_count = sum(1 for word in words if word in negative_words)
    neutral_count = sum(1 for word in words if word in neutral_words)
    
    total_sentiment_words = positive_count + negative_count + neutral_count
    
    if total_sentiment_words == 0:
        return {'sentiment': 'neutral', 'confidence': 0.3, 'explanation': 'No sentiment indicators found'}
    
    # Calculate sentiment based on word counts
    if positive_count > negative_count:
        sentiment = 'positive'
        confidence = min(0.9, 0.5 + (positive_count - negative_count) / len(words))
    elif negative_count > positive_count:
        sentiment = 'negative'
        confidence = min(0.9, 0.5 + (negative_count - positive_count) / len(words))
    else:
        sentiment = 'neutral'
        confidence = min(0.8, 0.4 + neutral_count / len(words))
    
    return {
        'sentiment': sentiment,
        'confidence': round(confidence, 2),
        'explanation': f'Found {positive_count} positive, {negative_count} negative, {neutral_count} neutral indicators'
    }

def generate_team_summary(standups, team_info=None):
    """Generate AI-powered team summary using OpenAI"""
    try:
        if not standups or not ai_enabled():
            return "Team summary unavailable"
        
        # Import OpenAI with new API format
        try:
            from openai import OpenAI
            client = OpenAI(api_key=os.getenv('OPENAI_API_KEY'))
        except ImportError:
            print("OpenAI package not installed or wrong version. Install with: pip install openai>=1.0.0")
            return f"Team completed {len(standups)} standups today. Check individual updates for details."
        
        # Prepare standup data for AI analysis
        standup_texts = []
        for standup in standups:
            entry = f"Team member update:\n"
            entry += f"Yesterday: {standup.get('yesterday', 'Not specified')}\n"
            entry += f"Today: {standup.get('today', 'Not specified')}\n"
            entry += f"Blockers: {standup.get('blockers', 'None')}\n\n"
            standup_texts.append(entry)
        
        combined_text = "\n".join(standup_texts)
        
        prompt = f"""
        Analyze the following team standups and provide a concise summary (2-3 sentences) focusing on:
        1. Overall team progress and momentum
        2. Key achievements or completed work
        3. Major blockers or challenges that need attention
        4. Team sentiment and morale
        
        Standups:
        {combined_text}
        
        Provide a professional, actionable summary suitable for managers:
        """
        
        # Updated OpenAI API call format (v1.0+)
        response = client.chat.completions.create(  # ✅ NEW FORMAT
            model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            messages=[{"role": "user", "content": prompt}],
            max_tokens=150,
            temperature=0.3
        )
        
        return response.choices[0].message.content.strip()
        
    except Exception as e:
        print(f"Error generating team summary: {e}")
        return f"Team completed {len(standups)} standups today. Check individual updates for details."
    
_connected_users = {}
_connections_lock = threading.Lock()


def revoke_sockets(user_ids):
    with _connections_lock:
        sessions = [sid for sid, uid in _connected_users.items() if uid in user_ids]
    for sid in sessions:
        socketio.server.disconnect(sid, namespace='/')


@socketio.on('connect')
def handle_connect(auth_data=None):
    try:
        token = (auth_data or {}).get('token')
        session['socket_uid'] = auth.verify_id_token(token)['uid']
    except Exception:
        return False
    with _connections_lock:
        _connected_users[request.sid] = session['socket_uid']
    emit('connection_response', {'status': 'Connected to Upstand server'})

@socketio.on('disconnect')
def handle_disconnect(reason=None):
    with _connections_lock:
        _connected_users.pop(request.sid, None)

def socket_member(collection, document_id):
    if db is None or not isinstance(document_id, str) or not document_id or '/' in document_id:
        return {}
    doc = db.collection(collection).document(document_id).get().to_dict() or {}
    uid = session.get('socket_uid')
    return doc if uid in doc.get('members', []) else {}


@socketio.on('join_team')
def handle_join_team(data):
    team_id = data.get('team_id')
    company_id = data.get('company_id', 'default')
    if company_id and socket_member('teams', team_id).get('company_id') == company_id:
        room = f"team_{company_id}_{team_id}"
        join_room(room)
        print(f"Client {request.sid} joined team room: {room}")
        emit('team_joined', {'team_id': team_id, 'room': room})

@socketio.on('leave_team')
def handle_leave_team(data):
    team_id = data.get('team_id')
    company_id = data.get('company_id', 'default')
    if team_id and company_id:
        room = f"team_{company_id}_{team_id}"
        leave_room(room)
        print(f"Client {request.sid} left team room: {room}")
        emit('status', {'msg': f'Left team {team_id}'})

@socketio.on('join_analytics')
def handle_join_analytics(data):
    company_id = data.get('company_id', 'default')
    if not socket_member('companies', company_id):
        return
    room = f"analytics_{company_id}"
    join_room(room)
    emit('status', {'msg': f'Joined analytics room for company {company_id}'})

@socketio.on('join_sprint')
def handle_join_sprint(data):
    sprint_id = data.get('sprint_id')
    if not isinstance(sprint_id, str) or not sprint_id or '/' in sprint_id or db is None:
        return
    sprint = db.collection('sprints').document(sprint_id).get().to_dict() or {}
    if socket_member('teams', sprint.get('team_id')):
        join_room(f'sprint_{sprint_id}')
        emit('status', {'msg': f'Joined sprint {sprint_id}'})

@socketio.on('leave_sprint')
def handle_leave_sprint(data):
    sprint_id = data.get('sprint_id')
    if sprint_id:
        leave_room(f'sprint_{sprint_id}')
        emit('status', {'msg': f'Left sprint {sprint_id}'})

@socketio.on('ping')
def handle_ping():
    emit('pong', {'timestamp': utc_now().isoformat()})

# ===== HEALTH AND UTILITY ROUTES =====
@app.route('/health', methods=['GET'])
def railway_health():
    return jsonify({'status': 'healthy', 'service': 'upstand-backend'})

@app.route('/api/health', methods=['GET'])
def api_health():
    try:
        if db is None:
            raise RuntimeError('Database unavailable')
        db.collection('health').document('readiness').get(timeout=3, retry=None)
    except Exception:
        return jsonify(status='degraded'), 503
    return jsonify(status='healthy')


@app.route('/api/teams', methods=['GET'])
@require_auth
def get_teams():
    """Get all teams for current user in the current company"""
    try:
        # Check database connection
        if not db:
            return jsonify({'error': 'Database connection not available'}), 503
            
        user_id = request.user_id
        company_id = request.company_id
        
        track_user_action('view_teams', {'company_id': company_id})
        
        # Query teams where user is a member and belongs to current company
        teams_ref = db.collection('teams')
        query = teams_ref.where(filter=FieldFilter('members', 'array_contains', user_id)).where(filter=FieldFilter('company_id', '==', company_id))
        teams = query.stream()
        
        team_list = []
        for team in teams:
            team_data = team.to_dict()
            team_data['id'] = team.id
            
            # Get user's role in this team
            user_role = 'DEVELOPER'  # default
            if 'member_roles' in team_data and user_id in team_data['member_roles']:
                user_role = team_data['member_roles'][user_id]
            
            # Count members
            member_count = len(team_data.get('members', []))
            
            # Get owner info
            owner_id = team_data.get('owner_id')
            owner_name = 'Unknown'
            if owner_id:
                try:
                    owner_user = auth.get_user(owner_id)
                    owner_name = owner_user.display_name or owner_user.email
                except:
                    owner_name = 'Unknown'
            
            team_list.append({
                'id': team_data['id'],
                'name': team_data.get('name', 'Unnamed Team'),
                'role': user_role,
                'member_count': member_count,
                'owner_name': owner_name,
                'owner_id': owner_id,
                'company_id': team_data.get('company_id'),
                'created_at': team_data.get('created_at'),
                'description': team_data.get('description', '')
            })
        
        return jsonify({
            'success': True,
            'teams': team_list
        })
        
    except Exception as e:
        print(f"Error fetching teams: {str(e)}")
        return jsonify({
            'success': False,
            'error': 'Failed to fetch teams'
        }), 500

@app.route('/api/teams/available', methods=['GET'])
@require_auth
def available_teams():
    docs = db.collection('teams').where(filter=FieldFilter('company_id', '==', request.company_id)).stream()
    teams = []
    for doc in docs:
        team = doc.to_dict()
        members = team.get('members', [])
        if request.user_id not in members:
            teams.append({'id': doc.id, 'name': team.get('name'), 'member_count': len(members)})
    return jsonify({'teams': teams})


@app.route('/api/teams', methods=['POST'])
@require_auth
def create_team():
    try:
        user_id = request.user_id
        user_email = request.user_email
        company_id = request.company_id
        
        data = request.get_json()
        team_name = data.get('name', '').strip()
        
        if not team_name:
            return jsonify({
                'success': False,
                'error': 'Team name is required'
            }), 400
        
        track_user_action('create_team', {'team_name': team_name})
        
        # Create team document
        team_doc = {
            'name': team_name,
            'description': data.get('description', ''),
            'owner_id': user_id,
            'company_id': company_id,
            'members': [user_id],  # Owner is automatically a member
            'member_roles': {
                user_id: 'OWNER'
            },
            'created_at': utc_now().isoformat(),
            'updated_at': utc_now().isoformat()
        }
        
        # Add to Firestore
        teams_ref = db.collection('teams')
        team_ref = teams_ref.add(team_doc)
        team_id = team_ref[1].id
        
        # Return created team info
        return jsonify({
            'success': True,
            'team': {
                'id': team_id,
                'name': team_name,
                'role': 'OWNER',
                'member_count': 1,
                'owner_name': user_email,
                'owner_id': user_id,
                'company_id': company_id,
                'created_at': team_doc['created_at'],
                'description': team_doc['description']
            }
        })
        
    except Exception as e:
        print(f"Error creating team: {str(e)}")
        return jsonify({
            'success': False,
            'error': 'Failed to create team'
        }), 500

def company_summary(doc):
    company = doc.to_dict()
    role = company.get('member_roles', {}).get(request.user_id, 'MEMBER')
    return {'id': doc.id, 'name': company.get('name', doc.id), 'role': role,
            'code': company.get('invite_code') if role == 'OWNER' else None}


@app.route('/api/companies', methods=['GET'])
@require_auth
def list_companies():
    if db is None:
        return jsonify({'error': 'Database unavailable'}), 503
    docs = db.collection('companies').where(filter=FieldFilter('members', 'array_contains', request.user_id)).stream()
    companies = {doc.id: company_summary(doc) for doc in docs}
    # Older clients created teams under company codes without creating company records.
    teams = db.collection('teams').where(filter=FieldFilter('members', 'array_contains', request.user_id)).stream()
    for team in teams:
        company_id = team.to_dict().get('company_id')
        if company_id and company_id not in companies:
            companies[company_id] = {'id': company_id, 'name': company_id, 'role': 'MEMBER'}
    return jsonify({'companies': list(companies.values())})


@app.route('/api/companies/join', methods=['POST'])
@require_auth
def join_company():
    if db is None:
        return jsonify({'error': 'Database unavailable'}), 503
    code = (request.get_json(silent=True) or {}).get('code')
    if not isinstance(code, str) or not code.strip():
        return jsonify({'error': 'Enter a company invite code'}), 400
    matches = db.collection('companies').where(filter=FieldFilter('invite_code', '==', code.strip())).limit(1).get()
    if not matches:
        return jsonify({'error': 'Company invite code was not found'}), 404
    company = matches[0]
    company.reference.update({'members': firestore.ArrayUnion([request.user_id])})
    return jsonify({'company': company_summary(company)})


@app.route('/api/companies', methods=['POST'])
@require_auth
def create_company():
    """Create a new company"""
    try:
        data = request.get_json()
        user_id = request.user_id
        user_email = request.user_email
        
        company_name = data.get('name', '').strip()
        company_domain = data.get('domain', '').strip()
        
        if not company_name:
            return jsonify({'error': 'Company name is required'}), 400
        
        # Generate invite code
        import secrets
        invite_code = secrets.token_urlsafe(8)
        
        company_data = {
            'name': company_name,
            'domain': company_domain,
            'invite_code': invite_code,
            'owner_id': user_id,
            'members': [user_id],
            'member_roles': {user_id: 'OWNER'},
            'member_joined': {user_id: utc_now().isoformat()},
            'created_at': utc_now().isoformat(),
            'updated_at': utc_now().isoformat()
        }
        
        # Create company
        company_ref = db.collection('companies').document()
        company_id = company_ref.id
        
        # Create user-company relationship  
        user_company_data = {
            'user_id': user_id,
            'company_id': company_id,
            'role': 'OWNER', 
            'joined_at': utc_now().isoformat(),
            'status': 'active'
        }
        
        batch = db.batch()
        batch.set(company_ref, company_data)
        batch.set(db.collection('user_companies').document(), user_company_data)
        batch.commit()
        
        track_user_action('create_company', {'company_id': company_id})
        
        return jsonify({
            'success': True,
            'company': {
                'id': company_id,
                'name': company_name,
                'role': 'OWNER',
                'invite_code': invite_code,
                'code': invite_code
            }
        })
        
    except Exception as e:
        print(f"Error creating company: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to create company'}), 500

@app.route('/api/teams/<team_id>', methods=['GET'])
@require_auth
def get_team(team_id):
    """Get specific team details"""
    try:
        user_id = request.user_id
        
        # Get team document
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        
        if not team_doc.exists:
            return jsonify({
                'success': False,
                'error': 'Team not found'
            }), 404
        
        team_data = team_doc.to_dict()
        
        # Check if user is a member
        if user_id not in team_data.get('members', []):
            return jsonify({
                'success': False,
                'error': 'Access denied - not a team member'
            }), 403
        
        # Get detailed member info
        members = []
        for member_id in team_data.get('members', []):
            try:
                member_user = auth.get_user(member_id)
                member_role = team_data.get('member_roles', {}).get(member_id, 'DEVELOPER')
                
                members.append({
                    'id': member_id,
                    'email': member_user.email,
                    'display_name': member_user.display_name,
                    'role': member_role,
                    'joined_at': team_data.get('member_joined', {}).get(member_id, team_data.get('created_at'))
                })
            except Exception as e:
                print(f"Error getting member info for {member_id}: {e}")
                continue
        
        return jsonify({
            'success': True,
            'team': {
                'id': team_id,
                'name': team_data.get('name'),
                'description': team_data.get('description', ''),
                'owner_id': team_data.get('owner_id'),
                'company_id': team_data.get('company_id'),
                'created_at': team_data.get('created_at'),
                'members': members,
                'member_count': len(members)
            }
        })
        
    except Exception as e:
        print(f"Error fetching team details: {str(e)}")
        return jsonify({
            'success': False,
            'error': 'Failed to fetch team details'
        }), 500

@app.route('/api/teams/<team_id>', methods=['DELETE'])
@require_auth
def delete_team(team_id):
    """Delete team (owner only)"""
    try:
        user_id = request.user_id
        
        # Get team document
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        
        if not team_doc.exists:
            return jsonify({
                'success': False,
                'error': 'Team not found'
            }), 404
        
        team_data = team_doc.to_dict()
        
        # Check if user is the owner
        if team_data.get('owner_id') != user_id:
            return jsonify({
                'success': False,
                'error': 'Only team owner can delete team'
            }), 403
        
        # Delete the team
        archive_record(team_ref)
        revoke_sockets(team_data.get('members', []))
        
        track_user_action('delete_team', {'team_id': team_id})
        
        return jsonify({
            'success': True,
            'message': 'Team deleted successfully'
        })
        
    except Exception as e:
        print(f"Error deleting team: {str(e)}")
        return jsonify({
            'success': False,
            'error': 'Failed to delete team'
        }), 500
    
# ===== STANDUP ROUTES =====
@app.route('/api/submit-standup', methods=['POST'])
@app.route('/api/standups', methods=['POST'])
@require_auth
def submit_standup():
    """Submit a daily standup"""
    try:
        user_id = request.user_id
        user_email = request.user_email
        company_id = request.company_id

        data = request.get_json() or {}
        team_id = data.get('team_id')
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400

        track_user_action('submit_standup', {'team_id': team_id}, team_id)

        # Verify team belongs to current company
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        if (not team_doc.exists or team_doc.to_dict().get('company_id') != company_id
                or request.user_id not in team_doc.to_dict().get('members', [])):
            return jsonify({'error': 'Team not found or access denied'}), 403

        today = utc_now().strftime('%Y-%m-%d')

        # Collect fields
        yesterday_text = data.get('yesterday', '') or ''
        today_text = data.get('today', '') or ''
        blockers_in = data.get('blockers', [])
        if isinstance(blockers_in, str):
            blockers_in = blockers_in.splitlines()
        if not isinstance(blockers_in, list) or not all(isinstance(item, str) for item in blockers_in):
            return jsonify({'error': 'Blockers must contain text'}), 400
        # Analyze text for insights
        blocker_keywords = detect_blockers(blockers_in)
        blocker_analysis = {"has_blockers": any(item.strip() for item in blockers_in), "keywords": blocker_keywords}
        sentiment_analysis = analyze_sentiment(f"{yesterday_text} {today_text}")

        standup_data = {
            'user_id': user_id,
            'user_email': user_email,
            'user_name': getattr(request, 'user_name', ''),
            'team_id': team_id,
            'company_id': company_id,
            'date': today,
            'yesterday': yesterday_text,
            'today': today_text,
            'blockers': data.get('blockers', ''),
            'blocker_analysis': blocker_analysis,
            'mood': data.get('mood', 5),
            'sentiment_analysis': sentiment_analysis,
            'created_at': utc_now().isoformat(),
        }

        # Store the update and all of its blockers in one commit.
        batch = db.batch()
        batch.set(db.collection('standups').document(), standup_data)
        created_ids = []
        for text in blockers_in:
            blocker = _blocker_doc(team_id, user_id, user_email, text)
            if blocker:
                ref = db.collection('blockers').document()
                batch.set(ref, {**blocker, 'company_id': company_id})
                created_ids.append(ref.id)
        batch.commit()

        team_summary = None
        standup_entries = []
        try:
            room = f"team_{company_id}_{team_id}"
            socketio.emit(
                'standup_update',
                {
                    'type': 'new_standup',
                    'standup': standup_data,
                },
                room=room,
            )

            # Get all today's standups for team summary
            today_standups = (
                db.collection('standups')
                .where(filter=FieldFilter('team_id', '==', team_id))
                .where(filter=FieldFilter('company_id', '==', company_id))
                .where(filter=FieldFilter('date', '==', today))
                .get()
            )

            standup_entries = [doc.to_dict() for doc in today_standups]
            try:
                team_summary = generate_team_summary(standup_entries) if ai_enabled() else None
            except Exception as e:
                app.logger.warning(f"AI summary skipped: {e}")
                team_summary = None

            socketio.emit(
                'standup_submitted',
                {
                    'user_email': user_email,
                    'team_id': team_id,
                    'sentiment': sentiment_analysis,
                    'has_blockers': blocker_analysis.get('has_blockers', False),
                },
                room=f"team_{company_id}_{team_id}",
            )
        except Exception:
            app.logger.warning('Post-submission notification or summary failed')

        resp = {
            'success': True,
            'message': 'Standup submitted successfully',
            'blocker_analysis': blocker_analysis,
            'sentiment': sentiment_analysis,
            'team_summary': team_summary,
            'team_standup_count': len(standup_entries),
        }
        # Debug fields so DevTools can confirm blocker writes
        resp['blocker_created_count'] = len(created_ids)
        resp['blocker_ids'] = created_ids
        return jsonify(resp), 200
    except Exception as e:
        print(f"Error submitting standup: {e}")
        traceback.print_exc()
        return jsonify({'error': 'Unable to complete request'}), 500

@app.route('/api/standups', methods=['GET'])
@require_auth
def get_standups():
    """Get standups for a team"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('view_standups', {'team_id': team_id}, team_id)
        
        # Get last 7 days of standups
        end_date = utc_now()
        start_date = end_date - timedelta(days=7)
        
        standups_ref = db.collection('standups')
        query = standups_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                          .where(filter=FieldFilter('company_id', '==', company_id))\
                          .where(filter=FieldFilter('date', '>=', start_date.strftime('%Y-%m-%d')))\
                          .order_by('date', direction=firestore.Query.DESCENDING)
        
        standups = list(query.stream())
        
        standup_list = []
        for standup in standups:
            standup_data = standup.to_dict()
            standup_data['id'] = standup.id
            standup_data['time'] = 'recently'  # Simple time display
            standup_list.append(standup_data)
        
        return jsonify({'success': True, 'standups': standup_list})
        
    except Exception as e:
        print(f"Error fetching standups: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch standups'}), 500

# ===== DASHBOARD ROUTES =====
@app.route('/api/dashboard', methods=['GET'])
@require_auth
def get_dashboard():
    """Get enhanced dashboard data for current user in current company"""
    try:
        user_id = request.user_id
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('view_dashboard', {'team_id': team_id}, team_id)
        
        # Verify team belongs to current company
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        if (not team_doc.exists or team_doc.to_dict().get('company_id') != company_id
                or request.user_id not in team_doc.to_dict().get('members', [])):
            return jsonify({'error': 'Team not found or access denied'}), 403
        
        # Get today's date
        today = utc_now().strftime('%Y-%m-%d')
        
        # Get today's standups for the team in current company
        team_standups = db.collection('standups').where(filter=FieldFilter('team_id', '==', team_id))\
                         .where(filter=FieldFilter('company_id', '==', company_id))\
                         .where(filter=FieldFilter('date', '==', today)).get()
        
        standup_count = len(list(team_standups))
        
        # Enhanced analysis of standups
        team_summary = ""
        sentiment_data = {'positive': 0, 'neutral': 0, 'negative': 0}
        active_blockers = []
        blocker_severity_counts = {'high': 0, 'medium': 0, 'low': 0}
        
        if standup_count > 0:
            standup_entries = []
            all_sentiments = []
            
            for doc in team_standups:
                entry = doc.to_dict()
                standup_entries.append({
                    'user': entry.get('user_email', 'Unknown'),
                    'yesterday': entry.get('yesterday', ''),
                    'today': entry.get('today', ''),
                    'blockers': entry.get('blockers', '')
                })
                
                # Collect sentiment data  
                sentiment_analysis = entry.get('sentiment_analysis', {})
                sentiment = sentiment_analysis.get('sentiment', 'neutral')
                all_sentiments.append(sentiment)
                if sentiment in sentiment_data:
                    sentiment_data[sentiment] += 1
            
            # Generate team summary
            team_summary = generate_team_summary(standup_entries) if ai_enabled() else None
        
        for doc in db.collection('blockers').where(filter=FieldFilter('team_id', '==', team_id)).where(filter=FieldFilter('status', '==', 'active')).stream():
            item = doc.to_dict()
            severity = item.get('severity', 'medium')
            blocker_severity_counts[severity] = blocker_severity_counts.get(severity, 0) + 1
            active_blockers.append({'user': item.get('user_email'), 'text': item.get('context'), 'severity': severity,
                                    'keyword': item.get('keyword')})

        # Calculate sentiment percentages
        total_sentiments = sum(sentiment_data.values())
        sentiment_percentages = {}
        for sentiment, count in sentiment_data.items():
            sentiment_percentages[sentiment] = round((count / total_sentiments * 100), 1) if total_sentiments > 0 else 0
        
        # Get recent retrospectives
        recent_retros = []
        try:
            retros_ref = db.collection('retrospectives')
            retros_query = retros_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                                   .where(filter=FieldFilter('company_id', '==', company_id))\
                                   .order_by('created_at', direction=firestore.Query.DESCENDING)\
                                   .limit(3)
            for retro in retros_query.stream():
                retro_data = retro.to_dict()
                recent_retros.append({
                    'id': retro.id,
                    'sprint_name': retro_data.get('sprint_name', 'Sprint Retrospective'),
                    'created_at': retro_data.get('created_at'),
                    'action_items_count': len(retro_data.get('action_items', []))
                })
        except Exception as e:
            print(f"Error fetching retrospectives: {e}")
        
        # Get recent standups for history
        recent_standups = []
        try:
            week_ago = (utc_now() - timedelta(days=7)).strftime('%Y-%m-%d')
            recent_standups_query = db.collection('standups')\
                                    .where(filter=FieldFilter('team_id', '==', team_id))\
                                    .where(filter=FieldFilter('company_id', '==', company_id))\
                                    .where(filter=FieldFilter('date', '>=', week_ago))\
                                    .order_by('date', direction=firestore.Query.DESCENDING)\
                                    .limit(10)
            
            for standup in recent_standups_query.stream():
                standup_data = standup.to_dict()
                recent_standups.append({
                'user': standup_data.get('user_email', 'Unknown'),
                'user_name': standup_data.get('user_name', standup_data.get('user_email', 'Unknown')),
                'date': standup_data.get('date'),
                'yesterday': standup_data.get('yesterday', ''),
                'today': standup_data.get('today', ''),
                'blockers': standup_data.get('blockers', ''),
                'sentiment': standup_data.get('sentiment_analysis', {}).get('sentiment', 'neutral'),
                'has_blockers': standup_data.get('blocker_analysis', {}).get('has_blockers', False)
            })
        except Exception as e:
            print(f"Error fetching recent standups: {e}")
        
        # Get velocity and completion metrics
        velocity_data = {'velocity': 0, 'trend': 'unknown'}
        completion_data = {'completion_rate': 0, 'total_tasks': 0}
        
        try:
            # Get last completed sprint for velocity
            sprints_ref = db.collection('sprints')
            completed_sprints = sprints_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                                         .where(filter=FieldFilter('company_id', '==', company_id))\
                                         .where(filter=FieldFilter('status', '==', 'completed'))\
                                         .order_by('completed_at', direction=firestore.Query.DESCENDING)\
                                         .limit(2).stream()
            
            completed_sprints_list = list(completed_sprints)
            if completed_sprints_list:
                latest_sprint = completed_sprints_list[0].to_dict()
                velocity_data['velocity'] = latest_sprint.get('final_analytics', {}).get('velocity', 0)
                
                # Calculate trend if we have multiple sprints
                if len(completed_sprints_list) > 1:
                    previous_sprint = completed_sprints_list[1].to_dict()
                    prev_velocity = previous_sprint.get('final_analytics', {}).get('velocity', 0)
                    current_velocity = velocity_data['velocity']
                    
                    if current_velocity > prev_velocity:
                        velocity_data['trend'] = 'up'
                    elif current_velocity < prev_velocity:
                        velocity_data['trend'] = 'down'
                    else:
                        velocity_data['trend'] = 'stable'
            
            # Get current week task completion
            week_start = utc_now() - timedelta(days=7)
            week_tasks = db.collection('tasks')\
                          .where(filter=FieldFilter('company_id', '==', company_id))\
                          .where(filter=FieldFilter('created_at', '>=', week_start.strftime('%Y-%m-%d')))\
                          .stream()
            
            total_tasks = 0
            completed_tasks = 0
            for task in week_tasks:
                task_data = task.to_dict()
                # Check if task belongs to team's sprint
                sprint_id = task_data.get('sprint_id')
                if sprint_id:
                    sprint_ref = db.collection('sprints').document(sprint_id)
                    sprint_doc = sprint_ref.get()
                    if sprint_doc.exists and sprint_doc.to_dict().get('team_id') == team_id:
                        total_tasks += 1
                        if task_data.get('status') == 'done':
                            completed_tasks += 1
            
            completion_data = {
                'completion_rate': round((completed_tasks / total_tasks * 100), 1) if total_tasks > 0 else 0,
                'total_tasks': total_tasks
            }
            
        except Exception as e:
            print(f"Error calculating metrics: {e}")
        
        # Get active sprint
        active_sprint = None
        try:
            active_sprint_query = db.collection('sprints')\
                                   .where(filter=FieldFilter('team_id', '==', team_id))\
                                   .where(filter=FieldFilter('company_id', '==', company_id))\
                                   .where(filter=FieldFilter('status', '==', 'active'))\
                                   .limit(1)
            
            for sprint in active_sprint_query.stream():
                sprint_data = sprint.to_dict()
                
                # Get tasks for progress calculation
                tasks = sprint_tasks(sprint.id)
                
                total_tasks = len(tasks)
                completed_tasks = sum(1 for task in tasks if task.to_dict().get('status') == 'done')
                
                active_sprint = {
                    'id': sprint.id,
                    'name': sprint_data.get('name', 'Current Sprint'),
                    'start_date': sprint_data.get('start_date'),
                    'end_date': sprint_data.get('end_date'),
                    'total_tasks': total_tasks,
                    'completed_tasks': completed_tasks,
                    'progress': round((completed_tasks / total_tasks * 100), 1) if total_tasks > 0 else 0
                }
        except Exception as e:
            print(f"Error fetching active sprint: {e}")
            active_sprint = None
        
        dashboard_data = {
            'standup_count': standup_count, 
            'team_summary': team_summary,
            'active_sprint': active_sprint,
            'recent_standups': recent_standups,
            'recent_retros': recent_retros,
            'sentiment_analysis': {
                'distribution': sentiment_data,
                'percentages': sentiment_percentages,
                'dominant_sentiment': max(sentiment_data.items(), key=lambda x: x[1])[0] if total_sentiments > 0 else 'neutral'
            },
            'blocker_analysis': {
                'active_blockers': active_blockers[:5],  # Show top 5
                'severity_counts': blocker_severity_counts,
                'total_blockers': len(active_blockers)
            },
            'quick_metrics': {
                'sprint_velocity': velocity_data.get('velocity', 0),
                'velocity_trend': velocity_data.get('trend', 'unknown'),
                'completion_rate': completion_data.get('completion_rate', 0),
                'total_tasks_week': completion_data.get('total_tasks', 0)
            }
        }
        
        return jsonify({
            'success': True,
            'dashboard': dashboard_data
        })
        
    except Exception as e:
        print(f"Error fetching dashboard data: {str(e)}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': 'Failed to fetch dashboard data'
        }), 500

# ===== SPRINT ROUTES =====
@app.route('/api/sprints', methods=['GET'])
@require_auth
def get_sprints():
    try:
        # Check database connection
        if not db:
            return jsonify({'error': 'Database connection not available'}), 503
        
        company_id = request.company_id
        team_id = request.args.get('team_id')
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('view_sprints', {'team_id': team_id}, team_id)
        
        sprints_ref = db.collection('sprints')
        query = sprints_ref.where(filter=FieldFilter('team_id', '==', team_id))
        sprints = (doc for doc in query.stream() if doc.to_dict().get('company_id', company_id) == company_id)
        
        sprint_list = []
        for sprint in sprints:
            sprint_data = sprint.to_dict()
            sprint_data['id'] = sprint.id
            
            # Get tasks for this sprint
            tasks_ref = db.collection('tasks')
            tasks = sprint_tasks(sprint.id)
            sprint_data['tasks'] = []
            
            # Calculate sprint metrics
            total_story_points = 0
            completed_story_points = 0
            task_status_counts = {'todo': 0, 'in_progress': 0, 'done': 0}
            
            for task in tasks:
                task_data = task.to_dict()
                task_data['id'] = task.id
                sprint_data['tasks'].append(task_data)
                
                # Track task metrics
                story_points = task_points(task_data)
                status = task_data.get('status', 'todo')
                
                total_story_points += story_points
                if status in task_status_counts:
                    task_status_counts[status] += 1
                
                if status == 'done':
                    completed_story_points += story_points
            
            # Calculate completion percentage
            completion_percentage = (completed_story_points / total_story_points * 100) if total_story_points > 0 else 0
            
            # Add analytics to sprint data
            sprint_data['analytics'] = {
                'total_story_points': total_story_points,
                'completed_story_points': completed_story_points,
                'completion_percentage': round(completion_percentage, 1),
                'task_counts': task_status_counts,
                'total_tasks': len(tasks)
            }
            
            # Get comments for this sprint
            comments_ref = db.collection('sprint_comments')
            comments_query = comments_ref.where(filter=FieldFilter('sprint_id', '==', sprint.id))\
                                       .order_by('created_at', direction=firestore.Query.DESCENDING)
            comments = list(comments_query.stream())
            
            sprint_data['comments'] = []
            for comment in comments:
                comment_data = comment.to_dict()
                comment_data['id'] = comment.id
                comment_data['time'] = 'recently'  # Simple time display
                sprint_data['comments'].append(comment_data)
            
            sprint_list.append(sprint_data)
        
        return jsonify({'success': True, 'sprints': sprint_list})
        
    except Exception as e:
        print(f"Error fetching sprints: {str(e)}")
        traceback.print_exc()
        return jsonify({'success': False, 'error': 'Failed to fetch sprints'}), 500

def sprint_fields(data):
    name = data.get('name')
    goals = data.get('goals', [])
    if not isinstance(name, str) or not name.strip() or not isinstance(goals, list) or not all(isinstance(g, str) for g in goals):
        raise ValueError('Enter a sprint name and valid goals')
    start = datetime.fromisoformat(data['startDate']).date()
    end = datetime.fromisoformat(data['endDate']).date()
    if not 0 < (end - start).days <= 366:
        raise ValueError('Choose a sprint duration between two days and one year')
    return {'name': name.strip(), 'goals': goals, 'start_date': start.isoformat(), 'end_date': end.isoformat()}


@app.route('/api/sprints', methods=['POST'])
@require_auth
def create_sprint():
    data = request.get_json()
    try:
        sprint = sprint_fields(data)
    except (TypeError, ValueError, KeyError):
        return jsonify(error='Enter a name, goals and valid sprint dates'), 400
    sprint.update(team_id=data['team_id'], company_id=request.company_id, status='planning',
                  description=data.get('description', ''), created_by=request.user_id,
                  created_at=utc_now().isoformat())
    ref = db.collection('sprints').document()
    ref.set(sprint)
    return jsonify(success=True, sprint={**sprint, 'id': ref.id}), 201


def archive_record(ref):
    # Preserve the original ID and child records for administrator recovery.
    @firestore.transactional
    def archive(transaction):
        snap = ref.get(transaction=transaction)
        if snap.exists:
            dest = db.collection('archived_' + ref.parent.id).document(ref.id)
            transaction.set(dest, {**snap.to_dict(), 'archived_at': _now_ts(), 'archived_by': request.user_id})
            transaction.delete(ref)
    archive(db.transaction())


@app.route('/api/sprints/<sprint_id>', methods=['PUT', 'DELETE'])
@require_auth
def change_sprint(sprint_id):
    ref = db.collection('sprints').document(sprint_id)
    if request.method == 'DELETE':
        archive_record(ref)
    else:
        try:
            fields = sprint_fields(request.get_json())
        except (TypeError, ValueError, KeyError):
            return jsonify(error='Enter a name, goals and valid sprint dates'), 400
        ref.update(fields)
    return jsonify(success=True)


@app.route('/api/sprints/<sprint_id>/assign', methods=['POST'])
@require_auth
def start_sprint(sprint_id):
    ref = db.collection('sprints').document(sprint_id)
    @firestore.transactional
    def start(transaction):
        sprint = ref.get(transaction=transaction).to_dict() or {}
        if sprint.get('status') == 'active':
            return True
        if (sprint.get('status') or 'planning') != 'planning':
            return False
        team = db.collection('teams').document(sprint['team_id'])
        team.get(transaction=transaction)
        active = ref.parent.where(filter=FieldFilter('team_id', '==', team.id)).where(filter=FieldFilter('status', '==', 'active'))
        if list(active.limit(1).stream(transaction=transaction)):
            return False
        transaction.update(team, {'updated_at': _now_ts().isoformat()})
        transaction.update(ref, {'status': 'active'})
        return True
    if not start(db.transaction()):
        return jsonify(error='Only a planned sprint can start and the team may have one active sprint'), 409
    return jsonify(success=True)


def sprint_tasks(sprint_id, transaction=None):
    # Canonical records take precedence over old demo records with the same ID.
    docs = {}
    for collection in ('sprint_tasks', 'tasks'):
        for doc in db.collection(collection).where(filter=FieldFilter('sprint_id', '==', sprint_id)).stream(transaction=transaction):
            docs[doc.id] = doc
    return list(docs.values())


def as_utc(value):
    if not value:
        return None
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace('Z', '+00:00'))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, AttributeError, ValueError):
        return None


def task_points(task):
    return int(task.get('estimate', task.get('points', 1)) or 0)


@app.route('/api/sprints/<sprint_id>/complete', methods=['POST'])
@require_auth
def complete_sprint(sprint_id):
    ref = db.collection('sprints').document(sprint_id)

    @firestore.transactional
    def complete(transaction):
        sprint = ref.get(transaction=transaction).to_dict() or {}
        if sprint.get('status') == 'completed':
            return sprint, sprint.get('final_analytics', {})
        if sprint.get('status') not in ('active', 'assigned'):
            return sprint, None
        tasks = [doc.to_dict() for doc in sprint_tasks(sprint_id, transaction)]
        total = sum(task_points(task) for task in tasks)
        done = sum(task_points(task) for task in tasks if task.get('status') == 'done')
        counts = Counter(task.get('status', 'todo') for task in tasks)
        metrics = {'total_story_points': total, 'completed_story_points': done, 'velocity': done,
                   'total_tasks': len(tasks), 'completion_percentage': round(100 * done / total, 1) if total else 0,
                   'task_counts': {status: counts[status] for status in ('todo', 'in_progress', 'done')}}
        transaction.update(ref, {'status': 'completed', 'completed_at': utc_now().isoformat(), 'final_analytics': metrics})
        return sprint, metrics

    sprint, metrics = complete(db.transaction())
    if metrics is None:
        return jsonify(error='Start the sprint before completing it'), 409
    if sprint.get('status') != 'completed':
        socketio.emit('sprint_completed', {'sprint_id': sprint_id, 'sprint_name': sprint.get('name'),
                      'final_analytics': metrics}, room=f"team_{request.company_id}_{sprint['team_id']}")
    return jsonify(success=True, final_analytics=metrics)


@app.route('/api/tasks', methods=['POST'])
@app.route('/api/tasks/<task_id>', methods=['PUT', 'DELETE'])
@require_auth
def save_task(task_id=None):
    data = request.get_json(silent=True) or {}
    creating = request.method == 'POST'
    if creating and not data.get('title'):
        return jsonify(error='A task title is required'), 400
    ref = (db.collection('tasks').document() if creating
           else db.collection(request.task_collection).document(task_id))
    @firestore.transactional
    def save(transaction):
        task = {} if creating else ref.get(transaction=transaction).to_dict()
        if task is None:
            return None, 404
        sprint_id = data.get('sprint_id') if creating else task['sprint_id']
        sprint_ref = db.collection('sprints').document(sprint_id)
        sprint = sprint_ref.get(transaction=transaction).to_dict()
        if not sprint or sprint.get('status') == 'completed':
            return None, 409
        now = utc_now().isoformat()
        old_status = task.get('status')
        if creating:
            task.update(sprint_id=sprint_id, company_id=request.company_id, team_id=sprint['team_id'],
                        status='todo', assignee='Unassigned', estimate=1, created_by=request.user_id, created_at=now)
        if request.method == 'DELETE':
            transaction.delete(ref)
        else:
            task.update({key: data[key] for key in ('title', 'assignee', 'status', 'estimate') if key in data})
            task['updated_at'] = now
            if old_status != task.get('status'):
                task['completed_at'] = now if task.get('status') == 'done' else None
            transaction.set(ref, task)
        transaction.update(sprint_ref, {'updated_at': now})
        return {**task, 'id': ref.id}, 200

    task, status = save(db.transaction())
    if task is None:
        return jsonify(error='Task unavailable or sprint closed'), status
    event = {'POST': 'task_created', 'PUT': 'task_updated', 'DELETE': 'task_deleted'}[request.method]
    socketio.emit(event, {'task': task, 'task_id': ref.id, 'sprint_id': task['sprint_id']}, room=f"sprint_{task['sprint_id']}")
    return jsonify(success=True, task=task)


@app.route('/api/teams/<team_id>/role', methods=['PUT'])
@require_auth
def update_team_member_role(team_id):
    """Update a team member's role"""
    try:
        user_id = request.user_id
        data = request.get_json()
        target_member_id = data.get('member_id')
        new_role = data.get('role')
        
        if not target_member_id or not new_role:
            return jsonify({'error': 'member_id and role are required'}), 400
        
        if new_role not in ['OWNER', 'MANAGER', 'DEVELOPER']:
            return jsonify({'error': 'Invalid role'}), 400
        
        # Get team document
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        
        if not team_doc.exists:
            return jsonify({'error': 'Team not found'}), 404
        
        team_data = team_doc.to_dict()
        
        # Check if user has permission (owner or manager)
        user_role = team_data.get('member_roles', {}).get(user_id, 'DEVELOPER')
        if user_role not in ['OWNER', 'MANAGER']:
            return jsonify({'error': 'Permission denied'}), 403
        
        # Update member role
        team_ref.update({
            f'member_roles.{target_member_id}': new_role,
            'updated_at': utc_now().isoformat()
        })
        
        return jsonify({
            'success': True,
            'message': 'Role updated successfully'
        })
        
    except Exception as e:
        print(f"Error updating member role: {str(e)}")
        return jsonify({'error': 'Failed to update role'}), 500

# ===== /api/blockers endpoints (list, resolve, priority) =====
@app.route("/api/blockers", methods=["GET"])
@require_auth
def api_list_blockers():
    team_id = request.args.get("team_id")
    status = request.args.get("status")
    severity = request.args.get("priority")  # optional: low|medium|high

    if not team_id:
        return jsonify({"error": "team_id is required"}), 400

    q = db.collection("blockers").where(filter=FieldFilter("team_id", "==", team_id))
    if status:
        q = q.where(filter=FieldFilter("status", "==", status))
    if severity:
        q = q.where(filter=FieldFilter("severity", "==", severity))

    # Prefer ordering by created_at, but fall back if an index is missing or field absent
    try:
        docs = list(
            q.order_by("created_at", direction=firestore.Query.DESCENDING)
             .limit(100)
             .stream()
        )
    except Exception as e:
        app.logger.warning(f"/api/blockers order_by fallback: {e}")
        docs = q.limit(100).stream()
    out = []
    for d in docs:
        obj = d.to_dict()
        obj["id"] = d.id
        # serialize Firestore timestamps to ISO for reliable rendering
        ts = obj.get("created_at")
        if hasattr(ts, "isoformat"):
            obj["created_at"] = ts.isoformat()
        out.append(obj)
    return jsonify({"blockers": out})


@app.route("/api/blockers/<blocker_id>/resolve", methods=["POST"])
@require_auth
def api_resolve_blocker(blocker_id):
    ref = db.collection("blockers").document(blocker_id)
    snap = ref.get()
    if not snap.exists:
        return jsonify({"error": "not_found"}), 404
    ref.update({"status": "resolved", "resolved_at": _now_ts()})
    return jsonify({"ok": True, "success": True})


@app.route("/api/blockers/<blocker_id>/priority", methods=["PUT", "POST"])
@require_auth
def api_update_blocker_priority(blocker_id):
    body = request.get_json(force=True, silent=True) or {}
    severity = (body.get("severity") or body.get("priority") or "").lower()
    if severity not in ("low", "medium", "high"):
        return jsonify({"error": "invalid_severity"}), 400
    ref = db.collection("blockers").document(blocker_id)
    if not ref.get().exists:
        return jsonify({"error": "not_found"}), 404
    ref.update({"severity": severity})
    return jsonify({"ok": True, "success": True})

@app.route('/api/blockers/<blocker_id>/escalate', methods=['POST'])
@require_auth
def escalate_blocker(blocker_id):
    db.collection('blockers').document(blocker_id).update({'severity': 'high', 'escalated': True})
    return jsonify(success=True)


@app.route("/api/blockers/count", methods=["GET"])
@require_auth
def blockers_count():
    team_id = request.args.get("team_id")
    if not team_id:
        return jsonify({"error": "team_id is required"}), 400
    q = db.collection("blockers").where(filter=FieldFilter("team_id", "==", team_id)).where(filter=FieldFilter("status", "==", "active"))
    n = sum(1 for _ in q.stream())
    return jsonify({"count": n})

@app.route("/api/blockers/stats", methods=["GET"])
@require_auth
def blockers_stats():
    team_id = request.args.get("team_id")
    if not team_id:
        return jsonify({"error": "team_id is required"}), 400

    q = db.collection("blockers").where(filter=FieldFilter("team_id", "==", team_id))
    all_items = [{**d.to_dict(), "id": d.id} for d in q.stream()]

    def c(pred):
        return sum(1 for x in all_items if pred(x))

    # Time window: start of current month (UTC)
    now_utc = datetime.now(timezone.utc)
    month_start = now_utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def parse_dt(val):
        # Accept Firestore Timestamp/datetime or ISO string
        if hasattr(val, "isoformat"):
            dt = val
        elif isinstance(val, str):
            try:
                dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            except Exception:
                return None
        else:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt

    # Core counts
    all_count = len(all_items)
    active_count = c(lambda x: x.get("status") == "active")
    resolved_total_count = c(lambda x: x.get("status") == "resolved")
    # Priority counts (active only)
    high_active = c(lambda x: x.get("severity") == "high" and x.get("status") == "active")
    medium_active = c(lambda x: x.get("severity") == "medium" and x.get("status") == "active")
    low_active = c(lambda x: x.get("severity") == "low" and x.get("status") == "active")
    # Resolved this month
    resolved_month_count = c(
        lambda x: x.get("status") == "resolved" and (lambda dt: dt is not None and dt >= month_start)(parse_dt(x.get("resolved_at")))
    )

    # Optional: rate of standups with blockers; unknown here → 0
    entries = [doc.to_dict() for doc in db.collection('standups').where(filter=FieldFilter('team_id', '==', team_id)).stream()]
    with_blockers = sum(bool(entry.get('blocker_analysis', {}).get('has_blockers') or entry.get('blockers')) for entry in entries)
    blocker_rate_pct = 100 * with_blockers / len(entries) if entries else None

    stats = {
        # Back-compat simple keys
        "all": all_count,
        "active": active_count,
        "resolved": resolved_total_count,
        "high": high_active,
        "medium": medium_active,
        "low": low_active,
        # New richer keys for cards
        "active_total": active_count,
        "high_total": high_active,
        "resolved_total": resolved_total_count,
        "resolved_month": resolved_month_count,
        "blocker_rate": blocker_rate_pct,
        "by_priority": {
            "high": high_active,
            "medium": medium_active,
            "low": low_active,
        },
    }
    return jsonify({"stats": stats})

# --- Sprint: progress ---
@app.route("/api/sprint/progress", methods=["GET"])
@require_auth
def api_sprint_progress():
    team_id = request.args.get("team_id")
    if not team_id:
        return jsonify({"success": False, "error": "team_id required"}), 400

    try:
        sprint_q = (
            db.collection("sprints")
            .where(filter=FieldFilter("team_id", "==", team_id))
            .where(filter=FieldFilter("status", "==", "active"))
            .limit(1)
            .get()
        )
        if not sprint_q:
            return jsonify({
                "success": True,
                "progress": {
                    "total_tasks": 0,
                    "completed_tasks": 0,
                    "total_points": 0,
                    "completed_points": 0,
                },
            })

        sprint = sprint_q[0].to_dict()
        sid = sprint.get("id") or sprint_q[0].id

        tasks = sprint_tasks(sid)
        total_tasks = len(tasks)
        completed_tasks = 0
        total_points = 0
        completed_points = 0
        for t in tasks:
            td = t.to_dict()
            pts = task_points(td)
            total_points += pts
            if td.get("status") == "done":
                completed_tasks += 1
                completed_points += pts

        return jsonify({
            "success": True,
            "progress": {
                "total_tasks": total_tasks,
                "completed_tasks": completed_tasks,
                "total_points": total_points,
                "completed_points": completed_points,
                "sprint_name": sprint.get("name"),
            },
        })
    except Exception as e:
        current_app.logger.exception("sprint progress error")
        return jsonify({"success": False, "error": "Unable to complete request"}), 500


# --- Sprint: burndown ---
@app.route("/api/sprint/burndown", methods=["GET"])
@require_auth
def api_sprint_burndown():
    team_id = request.args.get("team_id")
    if not team_id:
        return jsonify({"success": False, "error": "team_id required"}), 400

    try:
        s_q = (
            db.collection("sprints")
            .where(filter=FieldFilter("team_id", "==", team_id))
            .where(filter=FieldFilter("status", "==", "active"))
            .limit(1)
            .get()
        )
        if not s_q:
            return jsonify({"success": True, "burndown": {"labels": [], "ideal": [], "actual": []}})

        s = s_q[0].to_dict()
        sid = s.get("id") or s_q[0].id

        start = datetime.fromisoformat(s["start_date"])  # e.g., "2025-08-01T00:00:00"
        end = datetime.fromisoformat(s["end_date"])

        tasks = sprint_tasks(sid)

        total_points = sum(task_points(t.to_dict()) for t in tasks)

        labels = [d.strftime("%m/%d") for d in _date_range(start, end)]
        days = len(labels) if labels else 0
        if days <= 1 or total_points == 0:
            ideal = [total_points] * max(days, 1)
        else:
            step = total_points / (days - 1)
            ideal = [round(total_points - step * i, 2) for i in range(days)]

        done_by_day = {}
        for t in tasks:
            td = t.to_dict()
            if td.get("status") == "done":
                try:
                    c_at = datetime.fromisoformat(td.get("completed_at") or td["updated_at"])
                except Exception:
                    continue
                key = c_at.strftime("%Y-%m-%d")
                done_by_day[key] = done_by_day.get(key, 0) + task_points(td)

        cumulative_done = 0
        actual = []
        for d in _date_range(start, end):
            cumulative_done += done_by_day.get(d.strftime("%Y-%m-%d"), 0)
            remaining = max(total_points - cumulative_done, 0)
            actual.append(remaining if d.date() <= datetime.now(timezone.utc).date() else None)

        return jsonify({
            "success": True,
            "burndown": {
                "labels": labels,
                "ideal": ideal,
                "actual": actual,
                "total_points": total_points,
            },
        })
    except Exception as e:
        current_app.logger.exception("sprint burndown error")
        return jsonify({"success": False, "error": "Unable to complete request"}), 500


@app.route('/blockers/active', methods=['GET'])
@require_auth
def get_active_blockers_v2():
    """Return active blockers for a team from first-class blockers collection"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400

        q = db.collection('blockers') \
            .where(filter=FieldFilter('company_id', '==', company_id)) \
            .where(filter=FieldFilter('team_id', '==', team_id)) \
            .where(filter=FieldFilter('status', '==', 'active'))

        blockers = []
        for doc in q.stream():
            data = doc.to_dict()
            data['id'] = doc.id
            blockers.append(data)

        # Newest first if created_at is available
        blockers.sort(key=lambda b: b.get('created_at', ''), reverse=True)

        return jsonify({'success': True, 'blockers': blockers, 'total_count': len(blockers)})
    except Exception as e:
        print(f"Error fetching active blockers (v2): {e}")
        return jsonify({'success': False, 'error': 'Failed to fetch blockers'}), 500


@app.route('/blockers/<blocker_id>/resolve', methods=['POST'])
@require_auth
def resolve_blocker_v2(blocker_id):
    """Mark a blocker doc as resolved"""
    try:
        company_id = request.company_id
        user_email = request.user_email
        data = request.get_json() or {}
        resolution = (data.get('resolution') or '').strip()

        blocker_ref = db.collection('blockers').document(blocker_id)
        blocker_doc = blocker_ref.get()
        if not blocker_doc.exists:
            return jsonify({'error': 'Blocker not found'}), 404

        blocker = blocker_doc.to_dict()
        if blocker.get('company_id') != company_id:
            return jsonify({'error': 'Access denied'}), 403

        update = {
            'status': 'resolved',
            'resolved_at': utc_now().isoformat(),
            'resolved_by': user_email
        }
        if resolution:
            update['resolution'] = resolution

        blocker_ref.update(update)

        # Emit real-time update
        socketio.emit('blocker_resolved', {
            'blocker_id': blocker_id,
            'resolved_by': user_email,
            'team_id': blocker.get('team_id')
        }, room=f"team_{company_id}_{blocker.get('team_id')}")

        return jsonify({'success': True, 'message': 'Blocker resolved'})
    except Exception as e:
        print(f"Error resolving blocker (v2): {e}")
        return jsonify({'success': False, 'error': 'Failed to resolve blocker'}), 500


@app.route('/blockers/<blocker_id>/priority', methods=['PUT'])
@require_auth
def update_blocker_priority_v2(blocker_id):
    """Update blocker severity (priority)"""
    try:
        company_id = request.company_id
        user_email = request.user_email
        data = request.get_json() or {}
        new_priority = data.get('priority')
        if new_priority not in ['high', 'medium', 'low']:
            return jsonify({'error': 'Invalid priority'}), 400

        blocker_ref = db.collection('blockers').document(blocker_id)
        blocker_doc = blocker_ref.get()
        if not blocker_doc.exists:
            return jsonify({'error': 'Blocker not found'}), 404

        blocker = blocker_doc.to_dict()
        if blocker.get('company_id') != company_id:
            return jsonify({'error': 'Access denied'}), 403

        blocker_ref.update({
            'severity': new_priority,
            'updated_at': utc_now().isoformat()
        })

        # Optional audit log
        try:
            db.collection('blocker_updates').add({
                'blocker_id': blocker_id,
                'new_priority': new_priority,
                'updated_by': user_email,
                'updated_at': utc_now().isoformat(),
                'company_id': company_id
            })
        except Exception:
            pass

        return jsonify({'success': True, 'message': 'Priority updated'})
    except Exception as e:
        print(f"Error updating blocker priority (v2): {e}")
        return jsonify({'success': False, 'error': 'Failed to update priority'}), 500


@app.route('/blockers/<blocker_id>/analyze', methods=['POST'])
@require_auth
def analyze_blocker_v2(blocker_id):
    """Analyze blocker with OpenAI and store results on blocker doc"""
    try:
        if not ai_enabled():
            return jsonify({'error': 'AI analysis not available'}), 503

        company_id = request.company_id
        blocker_ref = db.collection('blockers').document(blocker_id)
        blocker_doc = blocker_ref.get()
        if not blocker_doc.exists:
            return jsonify({'error': 'Blocker not found'}), 404

        blocker = blocker_doc.to_dict()
        if blocker.get('company_id') != company_id:
            return jsonify({'error': 'Access denied'}), 403

        from openai import OpenAI
        client = OpenAI(api_key=os.getenv('OPENAI_API_KEY'))

        prompt = f"""
        Analyze this specific blocker and provide actionable insights:
        Blocker: "{blocker.get('keyword', '')}"
        Context: "{blocker.get('context', '')}"

        Please provide JSON with:
        {{
          "analysis": "brief analysis",
          "suggestions": ["suggestion1", "suggestion2"],
          "severity": "medium",
          "impact": "potential impact description"
        }}
        """

        response = client.chat.completions.create(
            model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            messages=[{"role": "user", "content": prompt}],
            max_tokens=300,
            temperature=0.3
        )

        ai_result = response.choices[0].message.content.strip()
        if ai_result.startswith('```json'):
            ai_result = ai_result[7:]
        if ai_result.endswith('```'):
            ai_result = ai_result[:-3]

        import json as _json
        analysis = _json.loads(ai_result)

        # Store summary on blocker doc
        blocker_ref.update({
            'ai_analysis': analysis.get('analysis', ''),
            'ai_suggestions': analysis.get('suggestions', []),
            'updated_at': utc_now().isoformat()
        })

        # Optional: historical log
        try:
            db.collection('blocker_ai_analyses').add({
                'blocker_id': blocker_id,
                'analysis': analysis,
                'analyzed_at': utc_now().isoformat(),
                'company_id': company_id
            })
        except Exception:
            pass

        return jsonify({'success': True, 'analysis': analysis})
    except Exception as e:
        print(f"Error analyzing blocker (v2): {e}")
        return jsonify({'success': False, 'error': 'Failed to analyze blocker'}), 500

# ===== COMMENT ROUTES =====
@app.route('/api/sprints/<sprint_id>/comments', methods=['POST'])
@require_auth
def add_sprint_comment(sprint_id):
    try:
        # Check database connection
        if not db:
            print("Database connection not available")
            return jsonify({'success': False, 'error': 'Database connection not available'}), 503
            
        data = request.json
        company_id = request.company_id
        
        print(f"Adding comment to sprint_id: {sprint_id}, company_id: {company_id}")
        
        track_user_action('add_comment', {'sprint_id': sprint_id})
        
        comment_data = {
            'sprint_id': sprint_id,
            'company_id': company_id,
            'author': request.user_name or request.user_email,
            'text': data.get('text'),
            'created_by': request.user_id,
            'created_at': utc_now().isoformat()
        }
        
        
        
        if not comment_data['text']:
            print("Comment text is required")
            return jsonify({'error': 'Comment text is required'}), 400
        
        print("Adding comment to database...")
        doc_ref = db.collection('sprint_comments').add(comment_data)
        comment_data['id'] = doc_ref[1].id
        comment_data['time'] = 'just now'  # For UI compatibility
        
        print(f"Comment created with id: {comment_data['id']}")
        
        # Emit real-time update
        try:
            socketio.emit('comment_added', {
                'comment': comment_data,
                'sprint_id': sprint_id
            }, room=f'sprint_{sprint_id}')
        except Exception as socket_error:
            print(f"Socket emit error: {socket_error}")
            # Don't fail the request if socket fails
        
        return jsonify({'success': True, 'comment': comment_data})
    except Exception as e:
        print(f"Error adding comment: {str(e)}")
        traceback.print_exc()
        return jsonify({'success': False, 'error': 'Failed to add comment'}), 500

@app.route('/api/sprints/<sprint_id>/comments', methods=['GET'])
@require_auth
def get_sprint_comments(sprint_id):
    try:
        track_user_action('view_comments', {'sprint_id': sprint_id})
        
        comments_ref = db.collection('sprint_comments')
        query = comments_ref.where(filter=FieldFilter('sprint_id', '==', sprint_id))\
                          .order_by('created_at', direction=firestore.Query.DESCENDING)
        comments = query.stream()
        
        comment_list = []
        for comment in comments:
            comment_data = comment.to_dict()
            comment_data['id'] = comment.id
            comment_data['time'] = 'recently'  # Simple time display
            comment_list.append(comment_data)
        
        return jsonify({'success': True, 'comments': comment_list})
    except Exception as e:
        print(f"Error fetching comments: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch comments'}), 500

# ===== RETROSPECTIVE ROUTES =====

@app.route('/api/retrospectives', methods=['GET'])
@require_auth
def get_retrospectives():
    """Get retrospectives for a team"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('view_retrospectives', {'team_id': team_id}, team_id)
        
        retros_ref = db.collection('retrospectives')
        query = retros_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                         .where(filter=FieldFilter('company_id', '==', company_id))\
                         .order_by('created_at', direction=firestore.Query.DESCENDING)\
                         .limit(10)
        
        retros = query.stream()
        
        retro_list = []
        for retro in retros:
            retro_data = retro.to_dict()
            retro_data['id'] = retro.id
            retro_list.append(retro_data)
        
        return jsonify({'success': True, 'retrospectives': retro_list})
        
    except Exception as e:
        print(f"Error fetching retrospectives: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch retrospectives'}), 500

@app.route('/api/retrospectives', methods=['POST'])
@require_auth
def create_retrospective():
    """Create a retrospective session"""
    try:
        data = request.get_json()
        company_id = request.company_id
        team_id = data.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('create_retrospective', {'team_id': team_id}, team_id)
        
        # Verify team belongs to current company
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        if (not team_doc.exists or team_doc.to_dict().get('company_id') != company_id
                or request.user_id not in team_doc.to_dict().get('members', [])):
            return jsonify({'error': 'Team not found or access denied'}), 403
        
        retro_data = {
            'team_id': team_id,
            'company_id': company_id,
            'sprint_name': data.get('sprint_name', ''),
            'what_went_well': data.get('what_went_well', []),
            'what_could_improve': data.get('what_could_improve', []),
            'action_items': data.get('action_items', []),
            'created_by': request.user_id,
            'created_at': utc_now().isoformat()
        }
        
        # Save retrospective
        doc_ref = db.collection('retrospectives').add(retro_data)
        retro_id = doc_ref[1].id
        
        return jsonify({
            'success': True,
            'retrospective_id': retro_id,
            'message': 'Retrospective created successfully'
        })
        
    except Exception as e:
        print(f"Error creating retrospective: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to create retrospective'}), 500
    
@app.route('/api/retrospective-feedback', methods=['POST'])
@require_auth
def submit_retrospective_feedback():
    """Submit retrospective feedback with AI analysis"""
    try:
        # Check database connection
        if not db:
            print("Database connection not available")
            return jsonify({'success': False, 'error': 'Database connection not available'}), 503
            
        data = request.get_json()
        company_id = request.company_id
        team_id = data.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        team = db.collection('teams').document(team_id).get().to_dict() or {}
        if team.get('company_id') != company_id or request.user_id not in team.get('members', []):
            return jsonify({'error': 'Team not found or access denied'}), 403
        if data.get('category') not in ('went_well', 'could_improve', 'action_items'):
            return jsonify({'error': 'Invalid category'}), 400
        if not isinstance(data.get('feedback'), str) or not data['feedback'].strip():
            return jsonify({'error': 'Feedback is required'}), 400

        # Use ISO timestamp instead of SERVER_TIMESTAMP for WebSocket compatibility
        current_time = utc_now().isoformat()
        
        feedback_data = {
            'team_id': team_id,
            'company_id': company_id,
            'category': data.get('category'),  # went_well, could_improve, action_items
            'feedback': data.get('feedback'),
            'anonymous': data.get('anonymous', True),
            'created_by': request.user_id if data.get('anonymous') is False else None,
            'created_at': current_time
        }
        
        # Basic AI analysis for the feedback
        feedback_text = feedback_data['feedback']
        category = feedback_data['category']
        
        analysis = {
            'themes': [{
                'title': f"{category.replace('_', ' ').title()} Feedback",
                'sentiment': 'positive' if category == 'went_well' else 'neutral' if category == 'action_items' else 'negative',
                'items': [feedback_text],
                'actionable': category == 'action_items' or 'should' in feedback_text.lower()
            }],
            'overall_sentiment': f"Team member provided {category.replace('_', ' ')} feedback",
            'suggested_actions': [f"Review and discuss: {feedback_text[:50]}..."] if len(feedback_text) > 50 else [f"Review: {feedback_text}"]
        }
        
        # Save to Firestore
        doc_ref = db.collection('retrospective_feedback').add(feedback_data)
        feedback_id = doc_ref[1].id
        
        print(f"✅ Retrospective feedback saved with ID: {feedback_id}")
        
        # Emit real-time update
        try:
            socketio.emit('retrospective_feedback_added', {
                'feedback_id': feedback_id,
                'team_id': team_id,
                'category': category,
                'anonymous': feedback_data['anonymous']
            }, room=f"team_{company_id}_{team_id}")
        except Exception as socket_error:
            print(f"Socket emit error: {socket_error}")
            # Don't fail the request if socket fails
        
        return jsonify({
            'success': True,
            'feedback_id': feedback_id,
            'analysis': analysis,
            'message': 'Feedback submitted successfully'
        })
        
    except Exception as e:
        print(f"Error submitting retrospective feedback: {str(e)}")
        traceback.print_exc()
        return jsonify({'success': False, 'error': 'Failed to submit feedback'}), 500


# ===== ANALYTICS ROUTES =====
@app.route('/api/analytics/team-velocity', methods=['GET'])
@require_auth
def get_team_velocity():
    """Get team velocity analytics"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('view_velocity_analytics', {'team_id': team_id}, team_id)
        
        # Get completed sprints for velocity calculation
        sprints_ref = db.collection('sprints')
        completed_sprints = sprints_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                                     .where(filter=FieldFilter('company_id', '==', company_id))\
                                     .where(filter=FieldFilter('status', '==', 'completed'))\
                                     .order_by('completed_at', direction=firestore.Query.DESCENDING)\
                                     .limit(10)
        
        velocity_data = []
        for sprint in completed_sprints.stream():
            sprint_data = sprint.to_dict()
            final_analytics = sprint_data.get('final_analytics', {})
            
            velocity_data.append({
                'sprint_name': sprint_data.get('name', 'Sprint'),
                'velocity': final_analytics.get('velocity', 0),
                'completion_percentage': final_analytics.get('completion_percentage', 0),
                'total_tasks': final_analytics.get('total_tasks', 0),
                'completed_at': sprint_data.get('completed_at')
            })
        
        # Calculate average velocity
        velocities = [sprint['velocity'] for sprint in velocity_data if sprint['velocity'] > 0]
        avg_velocity = statistics.mean(velocities) if velocities else 0
        
        return jsonify({
            'success': True,
            'velocity_data': velocity_data,
            'average_velocity': round(avg_velocity, 1),
            'sprint_count': len(velocity_data)
        })
        
    except Exception as e:
        print(f"Error fetching velocity analytics: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch velocity data'}), 500

@app.route('/api/analytics/sentiment-trends', methods=['GET'])
@require_auth
def get_sentiment_trends():
    """Get team sentiment trends over time"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('view_sentiment_analytics', {'team_id': team_id}, team_id)
        
        # Get last 30 days of standups
        end_date = utc_now()
        start_date = end_date - timedelta(days=30)
        
        standups_ref = db.collection('standups')
        query = standups_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                          .where(filter=FieldFilter('company_id', '==', company_id))\
                          .where(filter=FieldFilter('date', '>=', start_date.strftime('%Y-%m-%d')))\
                          .order_by('date')
        
        standups = query.stream()
        
        # Group by date and calculate daily sentiment
        daily_sentiment = defaultdict(list)
        
        for standup in standups:
            standup_data = standup.to_dict()
            date = standup_data.get('date')
            sentiment_analysis = standup_data.get('sentiment_analysis', {})
            sentiment = sentiment_analysis.get('sentiment', 'neutral')
            
            daily_sentiment[date].append(sentiment)
        
        # Calculate sentiment trends
        trend_data = []
        for date, sentiments in daily_sentiment.items():
            sentiment_counts = Counter(sentiments)
            
            trend_data.append({
                'date': date,
                'positive': sentiment_counts.get('positive', 0),
                'neutral': sentiment_counts.get('neutral', 0),
                'negative': sentiment_counts.get('negative', 0),
                'total_standups': len(sentiments)
            })
        
        # Sort by date
        trend_data.sort(key=lambda x: x['date'])
        
        return jsonify({
            'success': True,
            'sentiment_trends': trend_data,
            'date_range': {
                'start': start_date.strftime('%Y-%m-%d'),
                'end': end_date.strftime('%Y-%m-%d')
            }
        })
        
    except Exception as e:
        print(f"Error fetching sentiment trends: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch sentiment trends'}), 500

@app.route('/api/analytics/blocker-summary', methods=['GET'])
@require_auth
def get_blocker_summary():
    """Get team blocker analytics"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('view_blocker_analytics', {'team_id': team_id}, team_id)
        
        # Get last 30 days of standups with blockers
        end_date = utc_now()
        start_date = end_date - timedelta(days=30)
        
        standups_ref = db.collection('standups')
        query = standups_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                          .where(filter=FieldFilter('company_id', '==', company_id))\
                          .where(filter=FieldFilter('date', '>=', start_date.strftime('%Y-%m-%d')))
        
        standups = query.stream()
        
        blocker_data = {
            'total_standups': 0,
            'standups_with_blockers': 0,
            'blocker_severity_counts': {'high': 0, 'medium': 0, 'low': 0},
            'common_blocker_keywords': {},
            'blocker_trend': []
        }
        
        daily_blockers = defaultdict(int)
        
        for standup in standups:
            standup_data = standup.to_dict()
            blocker_data['total_standups'] += 1
            
            blocker_analysis = standup_data.get('blocker_analysis', {})
            if blocker_analysis.get('has_blockers'):
                blocker_data['standups_with_blockers'] += 1
                
                # Count severity
                severity = blocker_analysis.get('severity', 'low')
                if severity in blocker_data['blocker_severity_counts']:
                    blocker_data['blocker_severity_counts'][severity] += 1
                
                # Count common keywords
                for blocker in blocker_analysis.get('blockers', []):
                    keyword = blocker.get('keyword', '')
                    if keyword:
                        blocker_data['common_blocker_keywords'][keyword] = blocker_data['common_blocker_keywords'].get(keyword, 0) + 1
                
                # Daily trend
                date = standup_data.get('date')
                if date:
                    daily_blockers[date] += 1
        
        # Convert daily blockers to trend data
        for date, count in sorted(daily_blockers.items()):
            blocker_data['blocker_trend'].append({
                'date': date,
                'blocker_count': count
            })
        
        # Calculate percentage
        blocker_percentage = (blocker_data['standups_with_blockers'] / blocker_data['total_standups'] * 100) if blocker_data['total_standups'] > 0 else 0
        blocker_data['blocker_percentage'] = round(blocker_percentage, 1)
        
        return jsonify({
            'success': True,
            'blocker_analytics': blocker_data
        })
        
    except Exception as e:
        print(f"Error fetching blocker analytics: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch blocker analytics'}), 500

@app.route('/api/analytics/productivity-metrics', methods=['GET'])
@require_auth
def get_productivity_metrics():
    """Get team productivity metrics"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('view_productivity_metrics', {'team_id': team_id}, team_id)
        
        # Get last 90 days of data
        end_date = utc_now()
        start_date = end_date - timedelta(days=90)
        
        # Get standups count per week
        standups_ref = db.collection('standups')
        standups_query = standups_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                                    .where(filter=FieldFilter('company_id', '==', company_id))\
                                    .where(filter=FieldFilter('date', '>=', start_date.strftime('%Y-%m-%d')))
        
        standups = list(standups_query.stream())
        
        # Group standups by week
        weekly_standups = defaultdict(int)
        for standup in standups:
            standup_data = standup.to_dict()
            date_str = standup_data.get('date')
            if date_str:
                date_obj = datetime.strptime(date_str, '%Y-%m-%d')
                week_start = (date_obj - timedelta(days=date_obj.weekday())).strftime('%Y-%m-%d')
                weekly_standups[week_start] += 1
        
        # Get sprint completion rates
        sprints_ref = db.collection('sprints')
        sprints_query = sprints_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                                  .where(filter=FieldFilter('company_id', '==', company_id))\
                                  .where(filter=FieldFilter('status', '==', 'completed'))
        
        completed_sprints = list(sprints_query.stream())
        
        sprint_completion_rates = []
        total_velocity = 0
        
        for sprint in completed_sprints:
            sprint_data = sprint.to_dict()
            final_analytics = sprint_data.get('final_analytics', {})
            completion_rate = final_analytics.get('completion_percentage', 0)
            velocity = final_analytics.get('velocity', 0)
            
            sprint_completion_rates.append(completion_rate)
            total_velocity += velocity
        
        # Calculate metrics
        avg_completion_rate = statistics.mean(sprint_completion_rates) if sprint_completion_rates else 0
        avg_velocity = total_velocity / len(completed_sprints) if completed_sprints else 0
        avg_standups_per_week = statistics.mean(weekly_standups.values()) if weekly_standups else 0
        
        productivity_metrics = {
            'average_sprint_completion': round(avg_completion_rate, 1),
            'average_velocity': round(avg_velocity, 1),
            'average_standups_per_week': round(avg_standups_per_week, 1),
            'total_completed_sprints': len(completed_sprints),
            'weekly_standup_trend': [
                {'week': week, 'count': count} 
                for week, count in sorted(weekly_standups.items())
            ],
            'sprint_completion_trend': [
                {
                    'sprint_name': sprint.to_dict().get('name', 'Sprint'),
                    'completion_rate': sprint.to_dict().get('final_analytics', {}).get('completion_percentage', 0),
                    'completed_at': sprint.to_dict().get('completed_at')
                }
                for sprint in completed_sprints[-10:]  # Last 10 sprints
            ]
        }
        
        return jsonify({
            'success': True,
            'productivity_metrics': productivity_metrics
        })
        
    except Exception as e:
        print(f"Error fetching productivity metrics: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch productivity metrics'}), 500

# ===== BLOCKER MANAGEMENT ROUTES =====
# Add this entire section to your server/app.py file

@app.route('/api/blockers/active', methods=['GET'])
@require_auth
def get_active_blockers():
    """Get all active blockers for a team"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('view_active_blockers', {'team_id': team_id}, team_id)
        
        # Verify team belongs to current company
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        if (not team_doc.exists or team_doc.to_dict().get('company_id') != company_id
                or request.user_id not in team_doc.to_dict().get('members', [])):
            return jsonify({'error': 'Team not found or access denied'}), 403
        
        # Get last 30 days of standups with blockers
        end_date = utc_now()
        start_date = end_date - timedelta(days=30)
        
        standups_ref = db.collection('standups')
        query = standups_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                          .where(filter=FieldFilter('company_id', '==', company_id))\
                          .where(filter=FieldFilter('date', '>=', start_date.strftime('%Y-%m-%d')))
        
        standups = query.stream()
        
        blockers = []
        blocker_id_counter = 1
        
        for standup in standups:
            standup_data = standup.to_dict()
            blocker_analysis = standup_data.get('blocker_analysis', {})
            
            if blocker_analysis.get('has_blockers'):
                for blocker in blocker_analysis.get('blockers', []):
                    # Check if this blocker has been resolved
                    blocker_status = get_blocker_status(standup.id, blocker.get('keyword', ''))
                    
                    blockers.append({
                        'id': f"{standup.id}_{blocker_id_counter}",
                        'standup_id': standup.id,
                        'user_id': standup_data.get('user_id'),
                        'user_email': standup_data.get('user_email'),
                        'user_name': standup_data.get('user_name', standup_data.get('user_email')),
                        'keyword': blocker.get('keyword', ''),
                        'context': blocker.get('context', ''),
                        'severity': blocker.get('severity', 'low'),
                        'status': blocker_status.get('status', 'active'),
                        'created_at': standup_data.get('created_at'),
                        'date': standup_data.get('date'),
                        'standup_context': standup_data.get('blockers', ''),
                        'resolution': blocker_status.get('resolution'),
                        'resolved_at': blocker_status.get('resolved_at'),
                        'resolved_by': blocker_status.get('resolved_by'),
                        'escalated': blocker_status.get('escalated', False)
                    })
                    blocker_id_counter += 1
        
        # Sort by creation date, newest first
        blockers.sort(key=lambda x: x['created_at'], reverse=True)
        
        return jsonify({
            'success': True,
            'blockers': blockers,
            'total_count': len(blockers)
        })
        
    except Exception as e:
        print(f"Error fetching active blockers: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch blockers'}), 500

@app.route('/api/standup-blockers/<blocker_id>/resolve', methods=['POST'])
@require_auth
def resolve_standup_blocker(blocker_id):
    """Mark a blocker as resolved"""
    try:
        company_id = request.company_id
        user_id = request.user_id
        user_email = request.user_email
        data = request.get_json()
        
        resolution = data.get('resolution', '').strip()
        if not resolution:
            return jsonify({'error': 'Resolution description is required'}), 400
        
        # Parse blocker ID to get standup ID and blocker info
        parts = blocker_id.split('_')
        if len(parts) < 2:
            return jsonify({'error': 'Invalid blocker ID'}), 400
        
        standup_id = parts[0]
        
        # Verify the standup exists and belongs to user's company
        standup_ref = db.collection('standups').document(standup_id)
        standup_doc = standup_ref.get()
        
        if not standup_doc.exists:
            return jsonify({'error': 'Standup not found'}), 404
        
        standup_data = standup_doc.to_dict()
        if standup_data.get('company_id') != company_id:
            return jsonify({'error': 'Access denied'}), 403
        
        # Create or update blocker resolution record
        resolution_data = {
            'blocker_id': blocker_id,
            'standup_id': standup_id,
            'team_id': standup_data.get('team_id'),
            'company_id': company_id,
            'resolution': resolution,
            'resolved_by': user_email,
            'resolved_by_id': user_id,
            'resolved_at': utc_now().isoformat(),
            'status': 'resolved'
        }
        
        # Save resolution to blocker_resolutions collection
        db.collection('blocker_resolutions').add(resolution_data)
        
        track_user_action('resolve_blocker', {
            'blocker_id': blocker_id,
            'standup_id': standup_id,
            'team_id': standup_data.get('team_id')
        }, standup_data.get('team_id'))
        
        # Emit real-time update
        socketio.emit('blocker_resolved', {
            'blocker_id': blocker_id,
            'resolved_by': user_email,
            'resolution': resolution,
            'team_id': standup_data.get('team_id')
        }, room=f"team_{company_id}_{standup_data.get('team_id')}")
        
        return jsonify({
            'success': True,
            'message': 'Blocker resolved successfully'
        })
        
    except Exception as e:
        print(f"Error resolving blocker: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to resolve blocker'}), 500

@app.route('/api/standup-blockers/<blocker_id>/escalate', methods=['POST'])
@require_auth
def escalate_legacy_blocker(blocker_id):
    """Escalate a blocker to team lead/management"""
    try:
        company_id = request.company_id
        user_id = request.user_id
        user_email = request.user_email
        
        # Parse blocker ID to get standup ID
        parts = blocker_id.split('_')
        if len(parts) < 2:
            return jsonify({'error': 'Invalid blocker ID'}), 400
        
        standup_id = parts[0]
        
        # Verify the standup exists and belongs to user's company
        standup_ref = db.collection('standups').document(standup_id)
        standup_doc = standup_ref.get()
        
        if not standup_doc.exists:
            return jsonify({'error': 'Standup not found'}), 404
        
        standup_data = standup_doc.to_dict()
        if standup_data.get('company_id') != company_id:
            return jsonify({'error': 'Access denied'}), 403
        
        # Create escalation record
        escalation_data = {
            'blocker_id': blocker_id,
            'standup_id': standup_id,
            'team_id': standup_data.get('team_id'),
            'company_id': company_id,
            'escalated_by': user_email,
            'escalated_by_id': user_id,
            'escalated_at': utc_now().isoformat(),
            'status': 'escalated',
            'original_blocker': standup_data.get('blockers', ''),
            'original_user': standup_data.get('user_email', '')
        }
        
        # Save escalation
        db.collection('blocker_escalations').add(escalation_data)
        
        track_user_action('escalate_blocker', {
            'blocker_id': blocker_id,
            'standup_id': standup_id,
            'team_id': standup_data.get('team_id')
        }, standup_data.get('team_id'))
        
        # Emit real-time update to team leads
        socketio.emit('blocker_escalated', {
            'blocker_id': blocker_id,
            'escalated_by': user_email,
            'team_id': standup_data.get('team_id'),
            'severity': 'high',  # Escalated blockers are high priority
            'context': standup_data.get('blockers', '')
        }, room=f"team_{company_id}_{standup_data.get('team_id')}")
        
        return jsonify({
            'success': True,
            'message': 'Blocker escalated successfully'
        })
        
    except Exception as e:
        print(f"Error escalating blocker: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to escalate blocker'}), 500

@app.route('/api/blockers/analytics', methods=['GET'])
@require_auth
def get_blocker_analytics():
    """Get comprehensive blocker analytics for a team"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        track_user_action('view_blocker_analytics', {'team_id': team_id}, team_id)
        
        # Get last 30 days of data
        end_date = utc_now()
        start_date = end_date - timedelta(days=30)
        
        # Get standups with blockers
        standups_ref = db.collection('standups')
        query = standups_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                          .where(filter=FieldFilter('company_id', '==', company_id))\
                          .where(filter=FieldFilter('date', '>=', start_date.strftime('%Y-%m-%d')))
        
        standups = list(query.stream())
        
        # Calculate analytics
        total_standups = len(standups)
        standups_with_blockers = 0
        severity_counts = {'high': 0, 'medium': 0, 'low': 0}
        keyword_counts = defaultdict(int)
        daily_blocker_trend = defaultdict(int)
        user_blocker_counts = defaultdict(int)
        resolution_times = []
        
        for standup in standups:
            standup_data = standup.to_dict()
            blocker_analysis = standup_data.get('blocker_analysis', {})
            
            if blocker_analysis.get('has_blockers'):
                standups_with_blockers += 1
                severity = blocker_analysis.get('severity', 'low')
                severity_counts[severity] += 1
                
                # Count by date for trend
                date = standup_data.get('date')
                if date:
                    daily_blocker_trend[date] += 1
                
                # Count by user
                user_email = standup_data.get('user_email', 'Unknown')
                user_blocker_counts[user_email] += 1
                
                # Count keywords
                for blocker in blocker_analysis.get('blockers', []):
                    keyword = blocker.get('keyword', '')
                    if keyword:
                        keyword_counts[keyword] += 1
        
        # Get resolution data
        resolutions_ref = db.collection('blocker_resolutions')
        resolutions_query = resolutions_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                                         .where(filter=FieldFilter('company_id', '==', company_id))
        
        resolved_count = 0
        avg_resolution_time = 0
        
        for resolution in resolutions_query.stream():
            resolved_count += 1
            # Calculate resolution time if we have the data
            resolution_data = resolution.to_dict()
            resolved_at = resolution_data.get('resolved_at')
            # Note: We'd need to store blocker creation time to calculate this properly
        
        # Calculate blocker percentage
        blocker_percentage = (standups_with_blockers / total_standups * 100) if total_standups > 0 else 0
        
        # Prepare trend data
        trend_data = []
        for date, count in sorted(daily_blocker_trend.items()):
            trend_data.append({
                'date': date,
                'blocker_count': count
            })
        
        # Top keywords
        top_keywords = sorted(keyword_counts.items(), key=lambda x: x[1], reverse=True)[:10]
        
        # Top affected users
        top_users = sorted(user_blocker_counts.items(), key=lambda x: x[1], reverse=True)[:10]
        
        analytics = {
            'total_standups': total_standups,
            'standups_with_blockers': standups_with_blockers,
            'blocker_percentage': round(blocker_percentage, 1),
            'blocker_severity_counts': severity_counts,
            'resolved_blockers': resolved_count,
            'common_blocker_keywords': dict(top_keywords),
            'blocker_trend': trend_data,
            'top_affected_users': [{'user': user, 'count': count} for user, count in top_users],
            'summary': {
                'most_common_keyword': top_keywords[0][0] if top_keywords else 'None',
                'most_affected_user': top_users[0][0] if top_users else 'None',
                'trend_direction': 'increasing' if len(trend_data) >= 2 and trend_data[-1]['blocker_count'] > trend_data[-2]['blocker_count'] else 'stable'
            }
        }
        
        return jsonify({
            'success': True,
            'blocker_analytics': analytics
        })
        
    except Exception as e:
        print(f"Error fetching blocker analytics: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch analytics'}), 500

@app.route('/api/blockers/team-summary', methods=['GET'])
@require_auth
def get_team_blocker_summary():
    """Get a summary of team blockers for dashboard"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        # Get today's blockers
        today = utc_now().strftime('%Y-%m-%d')
        
        standups_ref = db.collection('standups')
        today_query = standups_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                                 .where(filter=FieldFilter('company_id', '==', company_id))\
                                 .where(filter=FieldFilter('date', '==', today))
        
        active_blockers = []
        high_priority_count = 0
        
        for standup in today_query.stream():
            standup_data = standup.to_dict()
            blocker_analysis = standup_data.get('blocker_analysis', {})
            
            if blocker_analysis.get('has_blockers'):
                severity = blocker_analysis.get('severity', 'low')
                if severity == 'high':
                    high_priority_count += 1
                
                for blocker in blocker_analysis.get('blockers', []):
                    # Check if still active
                    status = get_blocker_status(standup.id, blocker.get('keyword', ''))
                    if status.get('status') == 'active':
                        active_blockers.append({
                            'user': standup_data.get('user_name', standup_data.get('user_email')),
                            'keyword': blocker.get('keyword', ''),
                            'severity': severity,
                            'context': blocker.get('context', '')[:100] + '...' if len(blocker.get('context', '')) > 100 else blocker.get('context', '')
                        })
        
        return jsonify({
            'success': True,
            'summary': {
                'active_blockers_today': len(active_blockers),
                'high_priority_count': high_priority_count,
                'blockers': active_blockers[:5],  # Top 5 for dashboard
                'needs_attention': high_priority_count > 0
            }
        })
        
    except Exception as e:
        print(f"Error fetching team blocker summary: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch summary'}), 500

def get_blocker_status(standup_id, keyword):
    """Helper function to get the current status of a blocker"""
    try:
        # Check if blocker has been resolved
        resolutions_ref = db.collection('blocker_resolutions')
        resolution_query = resolutions_ref.where(filter=FieldFilter('standup_id', '==', standup_id)).limit(1)
        
        for resolution in resolution_query.stream():
            resolution_data = resolution.to_dict()
            return {
                'status': 'resolved',
                'resolution': resolution_data.get('resolution'),
                'resolved_at': resolution_data.get('resolved_at'),
                'resolved_by': resolution_data.get('resolved_by')
            }
        
        # Check if blocker has been escalated
        escalations_ref = db.collection('blocker_escalations')
        escalation_query = escalations_ref.where(filter=FieldFilter('standup_id', '==', standup_id)).limit(1)
        
        for escalation in escalation_query.stream():
            escalation_data = escalation.to_dict()
            return {
                'status': 'escalated',
                'escalated_at': escalation_data.get('escalated_at'),
                'escalated_by': escalation_data.get('escalated_by')
            }
        
        # Default to active
        return {'status': 'active'}
        
    except Exception as e:
        print(f"Error getting blocker status: {str(e)}")
        return {'status': 'active'}

# ===== TEAM MEMBER ROUTES =====
@app.route('/api/teams/<team_id>/members', methods=['POST'])
@require_auth
def add_team_member(team_id):
    """Add member to team (owner/manager only)"""
    try:
        user_id = request.user_id
        data = request.get_json()
        member_email = data.get('email', '').strip()
        member_role = data.get('role', 'DEVELOPER')
        
        if not member_email:
            return jsonify({'error': 'Member email is required'}), 400
        
        # Get team document
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        
        if not team_doc.exists:
            return jsonify({'error': 'Team not found'}), 404
        
        team_data = team_doc.to_dict()
        
        # Check if user has permission to add members
        user_role = team_data.get('member_roles', {}).get(user_id, 'DEVELOPER')
        if user_role not in ['OWNER', 'MANAGER']:
            return jsonify({'error': 'Permission denied'}), 403
        
        # Get member by email
        try:
            member_user = auth.get_user_by_email(member_email)
            member_id = member_user.uid
        except:
            return jsonify({'error': 'User not found'}), 404
        
        # Check if already a member
        if member_id in team_data.get('members', []):
            return jsonify({'error': 'User is already a team member'}), 400
        
        # Add member to team
        team_ref.update({
            'members': firestore.ArrayUnion([member_id]),
            f'member_roles.{member_id}': member_role,
            f'member_joined.{member_id}': utc_now().isoformat(),
            'updated_at': utc_now().isoformat()
        })
        
        track_user_action('add_team_member', {
            'team_id': team_id,
            'member_email': member_email,
            'member_role': member_role
        })
        
        return jsonify({
            'success': True,
            'message': 'Member added successfully',
            'member': {
                'id': member_id,
                'email': member_email,
                'role': member_role,
                'joined_at': utc_now().isoformat()
            }
        })
        
    except Exception as e:
        print(f"Error adding team member: {str(e)}")
        return jsonify({'error': 'Failed to add team member'}), 500

@app.route('/api/teams/<team_id>/members/<member_id>', methods=['DELETE'])
@require_auth
def remove_team_member(team_id, member_id):
    """Remove member from team (owner only)"""
    try:
        user_id = request.user_id
        
        # Get team document
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        
        if not team_doc.exists:
            return jsonify({'error': 'Team not found'}), 404
        
        team_data = team_doc.to_dict()
        
        # Check if user is owner
        if team_data.get('owner_id') != user_id:
            return jsonify({'error': 'Only team owner can remove members'}), 403
        
        # Can't remove owner
        if member_id == team_data.get('owner_id'):
            return jsonify({'error': 'Cannot remove team owner'}), 400
        
        # Remove member from team
        team_ref.update({
            'members': firestore.ArrayRemove([member_id]),
            f'member_roles.{member_id}': firestore.DELETE_FIELD,
            f'member_joined.{member_id}': firestore.DELETE_FIELD,
            'updated_at': utc_now().isoformat()
        })
        
        revoke_sockets([member_id])
        track_user_action('remove_team_member', {
            'team_id': team_id,
            'member_id': member_id
        })
        
        return jsonify({
            'success': True,
            'message': 'Member removed successfully'
        })
        
    except Exception as e:
        print(f"Error removing team member: {str(e)}")
        return jsonify({'error': 'Failed to remove team member'}), 500

@app.route('/api/teams/<team_id>/members/<member_id>/role', methods=['PUT'])
@require_auth
def update_member_role(team_id, member_id):
    """Update team member role"""
    try:
        user_id = request.user_id
        data = request.get_json()
        new_role = data.get('role')
        
        if new_role not in ['OWNER', 'MANAGER', 'DEVELOPER']:
            return jsonify({'error': 'Invalid role'}), 400
        
        # Get team document
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        
        if not team_doc.exists:
            return jsonify({'error': 'Team not found'}), 404
        
        team_data = team_doc.to_dict()
        
        # Check if user has permission (owner or manager)
        user_role = team_data.get('member_roles', {}).get(user_id, 'DEVELOPER')
        if user_role not in ['OWNER', 'MANAGER']:
            return jsonify({'error': 'Permission denied'}), 403
        
        # Update member role
        team_ref.update({
            f'member_roles.{member_id}': new_role,
            'updated_at': utc_now().isoformat()
        })
        
        return jsonify({
            'success': True,
            'message': 'Role updated successfully'
        })
        
    except Exception as e:
        print(f"Error updating member role: {str(e)}")
        return jsonify({'error': 'Failed to update role'}), 500

@app.route('/api/teams/<team_id>/leave', methods=['POST'])
@require_auth
def leave_team(team_id):
    team = db.collection('teams').document(team_id)
    if team.get().to_dict().get('owner_id') == request.user_id:
        return jsonify({'error': 'The team owner cannot leave'}), 400
    team.update({'members': firestore.ArrayRemove([request.user_id]),
                 f'member_roles.{request.user_id}': firestore.DELETE_FIELD,
                 f'member_joined.{request.user_id}': firestore.DELETE_FIELD})
    revoke_sockets([request.user_id])
    return jsonify({'success': True})


@app.route('/api/teams/<team_id>/join', methods=['POST'])
@require_auth
def join_team(team_id):
    """Join a team"""
    try:
        user_id = request.user_id
        user_email = request.user_email
        
        # Get team document
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        
        if not team_doc.exists:
            return jsonify({'error': 'Team not found'}), 404
        
        team_data = team_doc.to_dict()
        
        company_id = team_data.get('company_id')
        if not company_id or company_id != request.company_id:
            return jsonify({'error': 'Team not available'}), 403
        company = db.collection('companies').document(company_id).get().to_dict() or {}
        if user_id not in company.get('members', []):
            return jsonify({'error': 'Company membership required'}), 403

        # Check if already a member
        if user_id in team_data.get('members', []):
            return jsonify({'error': 'Already a team member'}), 400
        
        # Add user to team
        team_ref.update({
            'members': firestore.ArrayUnion([user_id]),
            f'member_roles.{user_id}': 'DEVELOPER',
            f'member_joined.{user_id}': utc_now().isoformat(),
            'updated_at': utc_now().isoformat()
        })
        
        return jsonify({
            'success': True,
            'message': 'Successfully joined team'
        })
        
    except Exception as e:
        print(f"Error joining team: {str(e)}")
        return jsonify({'error': 'Failed to join team'}), 500
    


# ===== ANALYTICS ROUTES =====
@app.route('/api/analytics/dashboard', methods=['GET'])
@require_auth
def get_analytics_dashboard():
    """Get comprehensive analytics dashboard"""
    try:
        company_id = request.company_id
        team_id = request.args.get('team_id')
        
        if not team_id:
            return jsonify({'error': 'team_id is required'}), 400
        
        # Get last 30 days of data
        end_date = utc_now()
        start_date = end_date - timedelta(days=30)
        
        # EXISTING FEATURE: User activity metrics
        activity_ref = db.collection('user_analytics')
        activity_query = activity_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                                   .where(filter=FieldFilter('company_id', '==', company_id))\
                                   .where(filter=FieldFilter('timestamp', '>=', start_date.isoformat()))
        
        activities = list(activity_query.stream())
        
        # Count activities by type (EXISTING)
        activity_counts = {}
        for activity in activities:
            action = activity.to_dict().get('action', 'unknown')
            activity_counts[action] = activity_counts.get(action, 0) + 1
        
        # EXISTING FEATURE: Sprint velocity data
        sprints_ref = db.collection('sprints')
        completed_sprints = sprints_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                                     .where(filter=FieldFilter('company_id', '==', company_id))\
                                     .where(filter=FieldFilter('status', '==', 'completed'))\
                                     .order_by('completed_at', direction=firestore.Query.DESCENDING)\
                                     .limit(10)
        
        velocity_data = []
        for sprint in completed_sprints.stream():
            sprint_info = sprint.to_dict()
            analytics = sprint_info.get('final_analytics', {})
            velocity_data.append({
                'name': sprint_info.get('name', 'Sprint'),
                'velocity': analytics.get('velocity', 0),
                'completion_rate': analytics.get('completion_percentage', 0),
                'completed_at': sprint_info.get('completed_at', '')
            })
        
        # EXISTING FEATURE: Blocker analysis from recent standups
        standups_ref = db.collection('standups')
        recent_standups_query = standups_ref.where(filter=FieldFilter('team_id', '==', team_id))\
                                           .where(filter=FieldFilter('company_id', '==', company_id))\
                                           .where(filter=FieldFilter('date', '>=', start_date.strftime('%Y-%m-%d')))
        
        blocker_stats = {'total_standups': 0, 'with_blockers': 0, 'high_severity': 0}
        recent_standups_list = list(recent_standups_query.stream())
        
        for standup in recent_standups_list:
            standup_data = standup.to_dict()
            blocker_stats['total_standups'] += 1
            
            blocker_analysis = standup_data.get('blocker_analysis', {})
            if blocker_analysis.get('has_blockers'):
                blocker_stats['with_blockers'] += 1
                if blocker_analysis.get('severity') == 'high':
                    blocker_stats['high_severity'] += 1
        
        # NEW FEATURE: Team Participation Analytics
        team_ref = db.collection('teams').document(team_id)
        team_doc = team_ref.get()
        team_members = team_doc.to_dict().get('members', []) if team_doc.exists else []
        total_members = len(team_members)

        # Active participation (standups + task completion)
        active_members = set()
        standup_members = set()

        # Check standup participation
        for standup in recent_standups_list:
            standup_data = standup.to_dict()
            user_id = standup_data.get('user_id')
            if user_id:
                active_members.add(user_id)
                standup_members.add(user_id)

        active_members.intersection_update(team_members)
        standup_members.intersection_update(team_members)
        lead_times = []
        completed_count = 0
        for sprint in db.collection('sprints').where(filter=FieldFilter('team_id', '==', team_id)).stream():
            for doc in sprint_tasks(sprint.id):
                task = doc.to_dict()
                completed = as_utc(task.get('completed_at') or task.get('updated_at'))
                if task.get('status') != 'done' or not completed or completed.date() < start_date.date():
                    continue
                completed_count += 1
                if task.get('created_by') in team_members:
                    active_members.add(task['created_by'])
                created = as_utc(task.get('created_at'))
                if created and completed >= created:
                    lead_times.append((completed - created).total_seconds() / 86400)

        participation_rate = (len(active_members) / total_members * 100) if total_members > 0 else 0
        standup_consistency = (len(standup_members) / total_members * 100) if total_members > 0 else 0

        # NEW FEATURE: Sentiment Trend (daily)
        daily_sentiment = defaultdict(lambda: {'positive': 0, 'neutral': 0, 'negative': 0, 'total': 0})

        for standup in recent_standups_list:
            standup_data = standup.to_dict()
            date = standup_data.get('date')
            sentiment = standup_data.get('sentiment_analysis', {}).get('sentiment', 'neutral')
            
            if date and sentiment in daily_sentiment[date]:
                daily_sentiment[date][sentiment] += 1
                daily_sentiment[date]['total'] += 1

        sentiment_trend = []
        for date in sorted(daily_sentiment.keys())[-7:]:  # Last 7 days
            data = daily_sentiment[date]
            if data['total'] > 0:
                sentiment_trend.append({
                    'date': date,
                    'positive_pct': round(data['positive'] / data['total'] * 100, 1),
                    'neutral_pct': round(data['neutral'] / data['total'] * 100, 1),
                    'negative_pct': round(data['negative'] / data['total'] * 100, 1)
                })

        avg_lead_time = sum(lead_times) / len(lead_times) if lead_times else None
        resolution_days = []
        for doc in db.collection('blockers').where(filter=FieldFilter('team_id', '==', team_id)).stream():
            blocker = doc.to_dict()
            resolved = as_utc(blocker.get('resolved_at'))
            created = as_utc(blocker.get('created_at'))
            if created and resolved and resolved >= created and resolved.date() >= start_date.date():
                resolution_days.append((resolved - created).total_seconds() / 86400)
        avg_blocker_resolution = sum(resolution_days) / len(resolution_days) if resolution_days else None

        return jsonify({
            'success': True,
            'analytics': {
                # EXISTING FEATURES (kept all)
                'user_activity': {
                    'total_actions': len(activities),
                    'by_type': activity_counts
                },
                'sprint_velocity': velocity_data,
                'blocker_stats': blocker_stats,
                # NEW FEATURES (added)
                'team_participation': {
                    'participation_rate': round(participation_rate, 1),
                    'standup_consistency': round(standup_consistency, 1),
                    'active_members': len(active_members),
                    'total_members': total_members
                },
                'sentiment_trend': sentiment_trend,
                'performance_metrics': {
                    'avg_lead_time_days': round(avg_lead_time, 1) if avg_lead_time is not None else None,
                    'tasks_completed': completed_count,
                    'avg_blocker_resolution_days': round(avg_blocker_resolution, 1) if avg_blocker_resolution is not None else None,
                    'blockers_resolved': len(resolution_days)
                },
                'date_range': {
                    'start': start_date.strftime('%Y-%m-%d'),
                    'end': end_date.strftime('%Y-%m-%d')
                }
            }
        })
        
    except Exception as e:
        print(f"Error fetching analytics dashboard: {str(e)}")
        return jsonify({'success': False, 'error': 'Failed to fetch analytics'}), 500

# ===== ERROR HANDLERS =====
@app.errorhandler(404)
def not_found(error):
    return jsonify({'error': 'Endpoint not found'}), 404

@app.errorhandler(500)
def internal_error(error):
    return jsonify({'error': 'Internal server error'}), 500

@app.errorhandler(403)
def forbidden(error):
    return jsonify({'error': 'Access forbidden'}), 403

@app.errorhandler(401)
def unauthorized(error):
    return jsonify({'error': 'Unauthorized access'}), 401

# ===== MAIN APPLICATION ENTRY POINT =====
if __name__ == '__main__':
    debug_mode = os.getenv('FLASK_DEBUG', 'False').lower() == 'true'
    port = int(os.getenv('PORT', '5000'))
    host = '0.0.0.0'  
    
    print(f"Starting Upstand server on {host}:{port}")
    print(f"Debug mode: {debug_mode}")
    print(f"Allowed origins: {allowed_origins}")
    print(f"Firebase status: {'Connected' if db else 'Not connected'}")
    print(f"OpenAI status: {'Configured' if os.getenv('OPENAI_API_KEY') else 'Not configured'}")
    print(f"WebSocket support: Enabled")
    print(f"Analytics: Enabled")
    
    socketio.run(app, 
                debug=debug_mode, 
                port=port, 
                host=host, 
                allow_unsafe_werkzeug=True)