import time
import threading
import os
import random
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
from pymongo import MongoClient
from datetime import datetime, timedelta

app = Flask(__name__)
CORS(app)

# --- 1. CONNECT TO MONGODB ---
try:
    client =MongoClient("mongodb://127.0.0.1:27017/")
    db = client.smartParking
    print("✅ Connected to MongoDB")
except Exception as e:
    print(f"❌ Connection Error: {e}")

spots_col = db.spots
history_col = db.transactions
users_col = db.users
logs_col = db.logs

# CONFIGURATION
BOOKING_TIME_LIMIT = 1800  # 30 Minutes
PRICING_12H = { 'Two': 10, 'Three': 30, 'Four': 50 }
SECONDS_12H = 12 * 60 * 60

# --- 2. INITIALIZATION ---
def init_db():
    if spots_col.count_documents({}) < 18:
        spots_col.delete_many({}) 
        new_spots = []
        for i in range(1, 7): new_spots.append({"spot_id": i, "status": "AVAILABLE", "allowed_type": "Two", "booked_at": None, "check_in_time": None})
        for i in range(7, 13): new_spots.append({"spot_id": i, "status": "AVAILABLE", "allowed_type": "Three", "booked_at": None, "check_in_time": None})
        for i in range(13, 19): new_spots.append({"spot_id": i, "status": "AVAILABLE", "allowed_type": "Four", "booked_at": None, "check_in_time": None})
        spots_col.insert_many(new_spots)
    
    if users_col.count_documents({"role": "ADMIN"}) == 0:
        users_col.insert_one({"user_id": "admin", "password": "admin123", "role": "ADMIN", "name": "System Admin", "phone": "0000000000"})

def log_activity(action, user, details=""):
    try: logs_col.insert_one({"action": action, "user": user, "details": details, "timestamp": datetime.now().isoformat()})
    except Exception: pass

def spot_to_json(spot):
    return {
        "id": spot["spot_id"],
        "status": spot["status"],
        "allowed_type": spot.get("allowed_type", "Four"),
        "bookedAt": spot.get("booked_at"),
        "checkInTime": spot.get("check_in_time"),
        "operator": spot.get("operator_name"),
        "vehicle": spot.get("vehicle_number"),
        "mobile": spot.get("mobile"),
        "type": spot.get("vehicle_type")
    }

# --- 3. BACKGROUND SWEEPER ---
def sweeper():
    while True:
        try:
            now = time.time()
            expired = spots_col.find({"status": "RESERVED"})
            for spot in expired:
                if spot.get("booked_at") and (now - spot["booked_at"] > BOOKING_TIME_LIMIT):
                    spots_col.update_one({"_id": spot["_id"]}, {
                        "$set": {"status": "AVAILABLE", "booked_at": None, "operator_name": None, "mobile": None}
                    })
                    log_activity("AUTO-CANCEL", "System", f"Spot {spot['spot_id']} released")
        except Exception: pass
        time.sleep(1)

# --- 4. AUTH ROUTES ---
@app.post('/login')
def login():
    data = request.json
    user = users_col.find_one({"user_id": data.get("user_id"), "password": data.get("password")})
    if user: return jsonify({"status": "success", "role": user["role"], "name": user["name"]})
    return jsonify({"status": "error", "message": "Invalid Credentials"}), 401

@app.post('/login/google')
def google_login():
    data = request.json
    email, name = data.get('email'), data.get('name')
    user = users_col.find_one({"user_id": email})
    if user:
        if user['role'] != 'CUSTOMER': return jsonify({"status": "error", "message": "Staff must use ID login."}), 403
        return jsonify({"status": "success", "role": "CUSTOMER", "name": user['name']})
    else:
        users_col.insert_one({"user_id": email, "password": "", "role": "CUSTOMER", "name": name, "phone": "", "auth_method": "GOOGLE"})
        return jsonify({"status": "success", "role": "CUSTOMER", "name": name})

@app.get('/users')
def get_users(): return jsonify(list(users_col.find({}, {"_id": 0})))

@app.post('/users')
def create_user():
    data = request.json
    if users_col.find_one({"user_id": data['user_id']}): return jsonify({"status": "error", "message": "Exists"})
    users_col.insert_one({"user_id": data['user_id'], "password": data['password'], "role": data['role'], "name": data['name'], "phone": data.get('phone', '')})
    return jsonify({"status": "success", "message": "Created"})

@app.put('/users/<user_id>')
def update_user(user_id):
    data = request.json
    update_fields = {k: v for k, v in data.items() if v}
    users_col.update_one({"user_id": user_id}, {"$set": update_fields})
    return jsonify({"status": "success", "message": "Updated"})

@app.delete('/users/<user_id>')
def delete_user(user_id):
    if user_id == 'admin': return jsonify({"status": "error"})
    users_col.delete_one({"user_id": user_id})
    return jsonify({"status": "success", "message": "Deleted"})

# --- 5. ANALYTICS ---
@app.get('/logs')
def get_logs(): return jsonify(list(logs_col.find({}, {"_id": 0}).sort("timestamp", -1).limit(50)))

@app.get('/analytics')
def get_analytics():
    now = datetime.now()
    today_start = datetime(now.year, now.month, now.day).isoformat()
    week_start = (now - timedelta(days=7)).isoformat()
    month_start = (now - timedelta(days=30)).isoformat()
    
    def calc(start):
        res = list(history_col.aggregate([{"$match": {"timestamp": {"$gte": start}}}, {"$group": {"_id": None, "rev": {"$sum": "$amount"}, "cnt": {"$sum": 1}}}]))
        return {"revenue": res[0]['rev'], "vehicles": res[0]['cnt']} if res else {"revenue": 0, "vehicles": 0}
        
    return jsonify({"today": calc(today_start), "week": calc(week_start), "month": calc(month_start)})

@app.get('/analytics/activity')
def get_activity_graph():
    dates = []
    counts = []
    now = datetime.now()
    for i in range(6, -1, -1):
        day = now - timedelta(days=i)
        day_str = day.strftime('%Y-%m-%d')
        cnt = logs_col.count_documents({"timestamp": {"$regex": f"^{day_str}"}})
        dates.append(day.strftime('%d %b'))
        counts.append(cnt)
    return jsonify({"labels": dates, "data": counts})

# --- 6. CORE ROUTES ---
@app.route('/')
def login_ui(): return send_from_directory('.', 'index.html')

@app.route('/dashboard/<role>')
def serve_dashboard(role):
    if role in ['CUSTOMER', 'ADMIN', 'CASHIER']: return send_from_directory('.', f'{role.lower()}.html')
    return "Access Denied"

@app.get('/spots')
def get_spots(): return jsonify([spot_to_json(s) for s in list(spots_col.find({}, {"_id": 0}).sort("spot_id", 1))])

@app.get('/history')
def get_history(): return jsonify(list(history_col.find({}, {"_id": 0}).sort("timestamp", -1).limit(20)))

@app.post('/book/<int:spot_id>')
def book_spot(spot_id):
    data = request.json
    spot = spots_col.find_one({"spot_id": spot_id})
    if not data.get('mobile'): return jsonify({"status": "error", "message": "Mobile Mandatory"}), 400
    if spot['allowed_type'] != data['type']: return jsonify({"status": "error", "message": "Wrong Type"}), 400
    
    spots_col.update_one({"spot_id": spot_id}, {"$set": {
        "status": "RESERVED", "booked_at": time.time(), "operator_name": data['operator'], 
        "vehicle_number": data['vehicle'], "mobile": data['mobile'], "vehicle_type": data['type']
    }})
    log_activity("BOOKING", "Customer", f"Spot {spot_id}")
    return jsonify({"status": "success"})

@app.post('/checkin/<int:spot_id>')
def checkin(spot_id):
    spots_col.update_one({"spot_id": spot_id}, {"$set": {"status": "OCCUPIED", "booked_at": None, "check_in_time": time.time()}})
    log_activity("CHECKIN", "Driver", f"Spot {spot_id}")
    return jsonify({"status": "success"})

@app.get('/bill/<int:spot_id>')
def get_bill(spot_id):
    spot = spots_col.find_one({"spot_id": spot_id})
    if not spot or spot["status"] != "OCCUPIED": return jsonify({"status": "error"})
    duration = int(time.time() - spot["check_in_time"])
    price = PRICING_12H.get(spot.get("vehicle_type", "Four"), 50)
    cost = round((duration / SECONDS_12H) * price, 2)
    return jsonify({"status": "success", "duration": duration, "cost": max(1.00, cost), "type": spot.get("vehicle_type")})

# ➤ UPDATED: Added Password Verification Logic
@app.post('/pay/<int:spot_id>')
def process_payment(spot_id):
    data = request.json
    
    # 1. Security Check for Cashier Operations
    if 'cashier_id' in data:
        cashier = users_col.find_one({"user_id": data['cashier_id']})
        if not cashier or cashier['password'] != data.get('password'):
            return jsonify({"status": "error", "message": "Authentication Failed: Wrong Password"}), 403

    spot = spots_col.find_one({"spot_id": spot_id})
    
    # Timestamps
    exit_ts = time.time()
    entry_ts = spot["check_in_time"]
    
    duration = int(exit_ts - entry_ts)
    price = PRICING_12H.get(spot.get("vehicle_type", "Four"), 50)
    cost = round((duration / SECONDS_12H) * price, 2)
    cost = max(1.00, cost)

    # Save History
    tx_id = f"TXN-{random.randint(10000,99999)}"
    history_col.insert_one({
        "tx_id": tx_id, "spotId": spot_id, "operator": spot["operator_name"], 
        "vehicle": spot["vehicle_number"], "mobile": spot["mobile"], "type": spot["vehicle_type"], 
        "mode": data.get("mode"), "collected_by": data.get("cashier_id", "ONLINE"), 
        "amount": cost, "duration": duration, "timestamp": datetime.now().isoformat()
    })

    # Clear Spot
    spots_col.update_one({"spot_id": spot_id}, {"$set": {"status": "AVAILABLE", "check_in_time": None, "operator_name": None, "mobile": None, "vehicle_number": None}})
    log_activity("PAYMENT", "System", f"Spot {spot_id} Released")

    # Return Receipt
    return jsonify({
        "status": "success", 
        "receipt": {
            "tx_id": tx_id,
            "amount": cost, 
            "mode": data.get("mode"), 
            "entry": datetime.fromtimestamp(entry_ts).strftime('%I:%M %p'),
            "exit": datetime.fromtimestamp(exit_ts).strftime('%I:%M %p'),
            "duration": duration,
            "vehicle": spot["vehicle_number"],
            "type": spot["vehicle_type"]
        }
    })

if __name__ == '__main__':
    init_db()
    threading.Thread(target=sweeper, daemon=True).start()
    app.run(port=5000, debug=True)