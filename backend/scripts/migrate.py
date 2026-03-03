"""
Migration script to import existing spec.yaml data into SQLite database
"""
import sys
import os

# Ensure the backend root (parent of this script's directory) is on the path
# so that `from app.xxx import ...` works regardless of where the script is run from.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import yaml
from sqlalchemy.orm import Session
from app.core.database import SessionLocal, init_db
from app.models import Dataset, Field, Metric, Relationship

def migrate_yaml_to_sqlite(yaml_file: str = "spec.yaml"):
    """Migrate data from YAML file to SQLite database"""
    
    print(f"🔄 Starting migration from {yaml_file}...")
    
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
        
        nodes = data.get('nodes', [])
        edges = data.get('edges', [])
        
        print(f"📊 Found {len(nodes)} nodes and {len(edges)} edges")
        
        # Migrate nodes
        datasets_created = 0
        metrics_created = 0
        
        for node in nodes:
            node_type = node.get('type')
            node_id = node.get('id')
            node_data = node.get('data', {})
            position = node.get('position', {})
            
            if node_type == 'dataset':
                # Create dataset
                dataset = Dataset(
                    id=node_id,
                    name=node_data.get('label', 'Unnamed Dataset'),
                    type=node_data.get('type', 'dimension'),
                    description=node_data.get('description', ''),
                    owner=node_data.get('owner', ''),
                    ai_instructions=node_data.get('aiInstructions'),
                    ai_synonyms=node_data.get('aiSynonyms', []),
                    position_x=position.get('x', 0),
                    position_y=position.get('y', 0)
                )
                db.add(dataset)
                db.flush()
                
                # Create fields
                columns = node_data.get('columns', [])
                for idx, col in enumerate(columns):
                    field_name = col.get('name', '').strip()
                    if not field_name:
                        print(f"    ⚠️  Skipping field with empty name in {dataset.name}")
                        continue
                    
                    field = Field(
                        dataset_id=dataset.id,
                        name=field_name,
                        data_type=col.get('type', 'VARCHAR'),
                        is_primary_key=col.get('isKey', False),
                        ai_synonyms=col.get('aiSynonyms', []),
                        position=idx
                    )
                    db.add(field)
                
                datasets_created += 1
                print(f"  ✅ Migrated dataset: {dataset.name} ({len(columns)} fields)")
            
            elif node_type == 'metric':
                # Create metric
                metric = Metric(
                    id=node_id,
                    name=node_data.get('label', 'Unnamed Metric'),
                    description=node_data.get('description', ''),
                    formula=node_data.get('logic', 'COUNT(*)'),
                    position_x=position.get('x', 0),
                    position_y=position.get('y', 0)
                )
                db.add(metric)
                metrics_created += 1
                print(f"  ✅ Migrated metric: {metric.name}")
        
        # Migrate edges (relationships)
        relationships_created = 0
        for edge in edges:
            relationship = Relationship(
                id=edge.get('id', f"edge-{edge.get('source')}-{edge.get('target')}"),
                source_id=edge.get('source'),
                target_id=edge.get('target'),
                source_handle=edge.get('sourceHandle'),
                target_handle=edge.get('targetHandle'),
                relationship_type='one_to_many'  # Default
            )
            db.add(relationship)
            relationships_created += 1
        
        # Commit all changes
        db.commit()
        
        print("\n✅ Migration completed successfully!")
        print(f"   📦 Datasets: {datasets_created}")
        print(f"   📊 Metrics: {metrics_created}")
        print(f"   🔗 Relationships: {relationships_created}")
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
    migrate_yaml_to_sqlite(yaml_file)
