"""
Migration script to import ONLY relationships from spec.yaml into SQLite database
This version skips existing datasets/metrics and only adds missing relationships
"""
import yaml
from sqlalchemy.orm import Session
from app.core.database import SessionLocal, init_db
from app.models.models import Relationship
import sys

def migrate_relationships_only(yaml_file: str = "spec.yaml"):
    """Migrate only relationships from YAML file to SQLite database"""
    
    print(f"🔄 Starting relationship migration from {yaml_file}...")
    
    # Initialize database
    init_db()
    db = SessionLocal()
    
    try:
        # Load YAML file
        with open(yaml_file, 'r') as f:
            data = yaml.safe_load(f)
        
        if not data:
            print("⚠️  YAML file is empty, nothing to migrate")
            return
        
        edges = data.get('edges', [])
        
        print(f"📊 Found {len(edges)} edges to migrate")
        
        # Get existing relationship IDs
        existing_relationships = {r.id for r in db.query(Relationship).all()}
        print(f"📦 Found {len(existing_relationships)} existing relationships in database")
        
        # Migrate edges (relationships)
        relationships_created = 0
        relationships_skipped = 0
        
        for edge in edges:
            edge_id = edge.get('id', f"edge-{edge.get('source')}-{edge.get('target')}")
            
            if edge_id in existing_relationships:
                print(f"  ⏭️  Skipping existing relationship: {edge_id}")
                relationships_skipped += 1
                continue
            
            relationship = Relationship(
                id=edge_id,
                source_id=edge.get('source'),
                target_id=edge.get('target'),
                source_handle=edge.get('sourceHandle'),
                target_handle=edge.get('targetHandle'),
                relationship_type='one_to_many'  # Default
            )
            db.add(relationship)
            relationships_created += 1
            print(f"  ✅ Created relationship: {edge_id} ({edge.get('source')} → {edge.get('target')})")
        
        # Commit all changes
        db.commit()
        
        print("\n✅ Relationship migration completed successfully!")
        print(f"   🔗 Relationships created: {relationships_created}")
        print(f"   ⏭️  Relationships skipped: {relationships_skipped}")
        print(f"   📊 Total relationships: {relationships_created + relationships_skipped}")
        print(f"\n💡 Database file: synthlayer.db")
        
    except Exception as e:
        db.rollback()
        print(f"\n❌ Migration failed: {str(e)}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    finally:
        db.close()

if __name__ == "__main__":
    yaml_file = sys.argv[1] if len(sys.argv) > 1 else "spec.yaml"
    migrate_relationships_only(yaml_file)
