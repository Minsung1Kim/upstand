import { auth } from '../firebase';
import { io } from 'socket.io-client';

class WebSocketService {
  constructor() {
    this.socket = null;
    this.isConnected = false;
    this.reconnectAttempts = 0;
    this.maxReconnectAttempts = 5;
    this.reconnectInterval = 1000;
  }

  connect(teamId, companyId) {
    const wsUrl = import.meta.env.REACT_APP_WEBSOCKET_URL || import.meta.env.REACT_APP_API_BASE_URL?.replace(/\/api\/?$/, '') || (import.meta.env.DEV ? 'http://localhost:5000' : window.location.origin);
    
    console.log('🔌 Attempting to connect to WebSocket:', wsUrl);
    
    try {
      this.socket = io(wsUrl, {
        auth: (done) => {
          const user = auth.currentUser;
          if (!user) return done({});
          user.getIdToken().then(token => done({ token })).catch(() => done({}));
        },
        // Try polling first, then upgrade to websocket if possible
        transports: ['polling', 'websocket'],
        upgrade: true,
        timeout: 20000,
        forceNew: true,
        reconnection: true,
        reconnectionDelay: 1000,
        reconnectionAttempts: 5,
        maxReconnectionAttempts: 5,
        // Additional Railway-specific options
        withCredentials: false,
        autoConnect: true,

      });

      this.setupEventHandlers(teamId, companyId);
      
    } catch (error) {
      console.error('❌ WebSocket connection error:', error);
    }
  }

  setupEventHandlers(teamId, companyId) {
    if (!this.socket) return;

    this.socket.on('connect', () => {
      console.log('✅ WebSocket connected successfully');
      console.log('🆔 Socket ID:', this.socket.id);
      this.isConnected = true;
      this.reconnectAttempts = 0;
      
      // Test the connection
      this.joinTeam(teamId, companyId);
    });

    this.socket.on('disconnect', (reason) => {
      console.log('🔌 WebSocket disconnected:', reason);
      this.isConnected = false;
      
    });

    this.socket.on('connect_error', (error) => {
      console.error('❌ WebSocket connection error:', error);
      console.log('🔄 Error details:', {
        message: error.message,
        description: error.description,
        context: error.context,
        type: error.type
      });
      
      this.isConnected = false;
      this.reconnectAttempts++;
      
    });

    this.socket.on('connected', (data) => {
      console.log('🎉 Server connection confirmed:', data);
    });

    this.socket.on('pong', (data) => {
      console.log('🏓 Pong received:', data);
    });

    // Real-time event handlers
    this.socket.on('standup_update', (data) => {
      window.dispatchEvent(new CustomEvent('standupUpdate', { detail: data }));
    });

    this.socket.on('team_activity', (data) => {
      console.log('👥 Team activity received:', data);
      window.dispatchEvent(new CustomEvent('teamActivity', { detail: data }));
    });

    this.socket.on('notification', (data) => {
      console.log('🔔 Notification received:', data);
      window.dispatchEvent(new CustomEvent('notification', { detail: data }));
    });

    this.socket.on('team_joined', (data) => {
      console.log('✅ Successfully joined team room:', data);
    });
  }

  joinTeam(teamId, companyId) {
    if (this.socket && this.isConnected) {
      console.log(`👥 Joining team room: ${teamId} in company: ${companyId}`);
      this.socket.emit('join_team', { team_id: teamId, company_id: companyId });
    } else {
      console.warn('⚠️ Socket not connected, cannot join team');
    }
  }

  leaveTeam(teamId, companyId) {
    if (this.socket && this.isConnected) {
      console.log(`👋 Leaving team room: ${teamId} in company: ${companyId}`);
      this.socket.emit('leave_team', { team_id: teamId, company_id: companyId });
    }
  }

  disconnect() {
    if (this.socket) {
      console.log('🔌 Manually disconnecting WebSocket');
      this.socket.removeAllListeners();
      this.socket.disconnect();
      this.socket = null;
      this.isConnected = false;
    }
  }

  getConnectionStatus() {
    return this.isConnected ? 'Connected' : 'Disconnected';
  }

  // Utility method to test connection
  testConnection() {
    if (this.socket && this.isConnected) {
      this.socket.emit('ping');
      return true;
    }
    return false;
  }
}

// Create singleton instance
const webSocketService = new WebSocketService();

export default webSocketService;