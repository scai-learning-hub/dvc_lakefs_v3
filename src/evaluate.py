import pandas as pd
import numpy as np
import yaml
import os
import json
from sklearn.metrics import accuracy_score, precision_score, recall_score, f1_score, roc_auc_score 

from sklearn.ensemble import RandomForestClassifier



def evaluate_model():
    with open("params.yaml") as f:
        params = yaml.safe_load(f)
    mp=params["model"]


    train =pd.read_csv("data/processed/train.csv")
    test=pd.read_csv("data/processed/test.csv")

    features=[col for col in train.columns if col!="target"]

    X_train,y_train=train[features],train["target"]
    X_test,y_test=test[features],test["target"]

    model=RandomForestClassifier(n_estimators=mp["n_estimators"], max_depth=mp["max_depth"], random_state=42, n_jobs=-1,min_samples_split=mp["min_samples_split"])
    model.fit(X_train,y_train)
    y_pred=model.predict(X_test)
    probs=model.predict_proba(X_test)[:,1]

    full=pd.concat([train,test])

    model_metrics={"accuracy": accuracy_score(y_test,y_pred),
                   "f1": f1_score(y_test,y_pred), 
                   "roc_auc": roc_auc_score(y_test,probs)   
                   }
    data_matices={
        "total_rows": len(full),
        "train_rows": len(train),
        "test_rows": len(test)     ,
        "n_features": len(features),
        "class_balance": round(float(full["target"].mean()),4),

        "feature_mean": round(float(full[features].mean().mean()),4),
        "feature_std": round(float(full[features].std().mean()),4)  
    }

    # acc=accuracy_score(y_test,y_pred)
    # prec=precision_score(y_test,y_pred)
    # rec=recall_score(y_test,y_pred)
    # f1=f1_score(y_test,y_pred)
 

    # print(f"Accuracy: {acc:.4f}")
    # print(f"Precision: {prec:.4f}")
    # print(f"Recall: {rec:.4f}")
    # print(f"F1 Score: {f1:.4f}")
    os.makedirs("reports", exist_ok=True)
    with open("reports/metrics.json", "w") as f:
        json.dump(model_metrics, f, indent=2)
    with open("reports/data_metrics.json", "w") as f:
        json.dump(data_matices, f, indent=2)
        
    fi=pd.DataFrame({"feature": features, "importance": model.feature_importances_}).sort_values("importance", ascending=False)
    fi.sort_values("importance", ascending=False).to_csv("reports/feature_importance.csv", index=False)


if __name__ == "__main__":
    evaluate_model()