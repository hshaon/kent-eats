// Scoped MongoDB accounts (Chapter 16). Run once as an admin:
//   mongosh "mongodb://localhost:27017/admin" scripts/create_mongo_users.js
// Then start mongod with authentication enabled and set:
//   MONGODB_URI=mongodb://kent_eats_app:<password>@localhost:27017/kent_eats?authSource=kent_eats
//   MONGODB_REPORTS_URI=mongodb://kent_eats_reports:<password>@localhost:27017/kent_eats?authSource=kent_eats
const kentEats = db.getSiblingDB("kent_eats");

// The web app: read + write its own database, nothing else.
kentEats.createUser({
  user: "kent_eats_app",
  pwd: passwordPrompt(),
  roles: [{ role: "readWrite", db: "kent_eats" }],
});

// The Reports page: read only. Even a bug in reports.py cannot change data.
kentEats.createUser({
  user: "kent_eats_reports",
  pwd: passwordPrompt(),
  roles: [{ role: "read", db: "kent_eats" }],
});
