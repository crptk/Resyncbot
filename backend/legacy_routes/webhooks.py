from backend.legacy_routes.shared import *  # noqa: F403
from backend.legacy_routes.system import format_file_size, get_current_performance_stats, require_api_secret

@app.route('/topgg/webhook', methods=['POST'])
def topgg_webhook():
    """Handle Top.gg voting webhooks"""
    try:
        # Verify the webhook (Top.gg sends a secret header)
        auth_header = request.headers.get('Authorization', '')
        
        if Config.TOPGG_WEBHOOK_SECRET and auth_header != Config.TOPGG_WEBHOOK_SECRET:
            logger.warning("Invalid Top.gg webhook authorization")
            return jsonify({'error': 'Unauthorized'}), 401
        
        # Add this logging at the very start
        logger.info(f"[TOPGG] Webhook called - Headers: {dict(request.headers)}")
        logger.info(f"[TOPGG] Request data: {request.get_data()}")
        
        # Verify the webhook (Top.gg sends a secret header)
        auth_header = request.headers.get('Authorization', '')
        logger.info(f"[TOPGG] Auth header: {auth_header}")
        
        if Config.TOPGG_WEBHOOK_SECRET and auth_header != Config.TOPGG_WEBHOOK_SECRET:
            logger.warning("Invalid Top.gg webhook authorization")
            return jsonify({'error': 'Unauthorized'}), 401
        
        data = request.get_json()
        
        if not data:
            return jsonify({'error': 'No data provided'}), 400
        
        user_id = data.get('user')
        vote_type = data.get('type', 'upvote')  # Top.gg sends 'upvote' or 'test'
        
        if not user_id:
            return jsonify({'error': 'No user ID provided'}), 400
        
        try:
            user_id = int(user_id)
        except ValueError:
            return jsonify({'error': 'Invalid user ID'}), 400
        
        logger.info(f"Received Top.gg vote from user {user_id}, type: {vote_type}")
        
        # Record the vote and potentially reset limits
        if vote_type == 'upvote':  # Only process actual votes, not tests
            limits_reset = voting_manager.record_vote(user_id)
            
            if limits_reset:
                logger.info(f"Reset daily limits for user {user_id} via Top.gg vote")
                return jsonify({'status': 'success', 'limits_reset': True}), 200
            else:
                logger.info(f"User {user_id} voted but already reset limits today")
                return jsonify({'status': 'success', 'limits_reset': False}), 200
        else:
            # Test webhook or other type
            return jsonify({'status': 'success', 'message': 'Test webhook received'}), 200
            
    except Exception as e:
        logger.error(f"Error processing Top.gg webhook: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@app.route('/topgg/health', methods=['GET'])
def topgg_health():
    """Top.gg webhook health check"""
    return jsonify({'status': 'voting system healthy'}), 200


@app.route('/stripe/webhook', methods=['POST'])
def stripe_webhook():
    """Stripe webhook endpoint"""
    
    try:
        payload = request.get_data()
        signature = request.headers.get('Stripe-Signature')

        result = stripe_handler.handle_webhook(payload, signature)
        
        
        if result:
            return jsonify({'status': 'success'}), 200
        else:
            return jsonify({'status': 'error'}), 400
            
    except Exception as e:
        import traceback
        return jsonify({'status': 'error'}), 500


@app.route('/stripe/health', methods=['GET'])
def stripe_health():
    """Stripe health check"""
    return jsonify({'status': 'stripe integration healthy'}), 200


