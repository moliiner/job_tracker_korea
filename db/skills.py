"""
Normalización de skills: unifica los nombres que devuelve el LLM
("ReactJS", "react.js" -> "React") para que el ranking de skills sea fiable.
"""
import re

# alias (minúsculas, espacios colapsados) -> nombre canónico
SKILL_ALIASES = {
    "react.js": "React", "reactjs": "React", "react js": "React",
    "node": "Node.js", "nodejs": "Node.js", "node js": "Node.js",
    "vue.js": "Vue", "vuejs": "Vue",
    "next.js": "Next.js", "nextjs": "Next.js",
    "js": "JavaScript", "javascript": "JavaScript", "es6": "JavaScript",
    "ts": "TypeScript", "typescript": "TypeScript",
    "golang": "Go",
    "c sharp": "C#", "csharp": "C#",
    "vb.net": "VB.NET", "vb": "VB.NET", "visual basic .net": "VB.NET",
    ".net core": ".NET", ".net framework": ".NET", "dotnet": ".NET", ".net": ".NET",
    "asp.net core": "ASP.NET", "asp.net": "ASP.NET",
    "postgres": "PostgreSQL", "postgresql": "PostgreSQL",
    "mssql": "SQL Server", "ms sql": "SQL Server", "ms sql server": "SQL Server",
    "microsoft sql server": "SQL Server", "sql server": "SQL Server",
    "tsql": "T-SQL", "t-sql": "T-SQL",
    "mysql": "MySQL", "mongodb": "MongoDB", "mongo": "MongoDB", "redis": "Redis",
    "amazon web services": "AWS", "aws": "AWS",
    "google cloud": "GCP", "google cloud platform": "GCP", "gcp": "GCP",
    "microsoft azure": "Azure", "azure": "Azure",
    "s3": "S3", "amazon s3": "S3", "aws s3": "S3",
    "k8s": "Kubernetes", "kubernetes": "Kubernetes", "docker": "Docker",
    "ci/cd": "CI/CD", "cicd": "CI/CD", "ci cd": "CI/CD",
    "github actions": "GitHub Actions", "git": "Git", "github": "GitHub",
    "rest": "REST API", "rest api": "REST API", "rest apis": "REST API",
    "restful": "REST API", "restful api": "REST API", "restful apis": "REST API",
    "microservice": "Microservices", "microservices": "Microservices",
    "ml": "Machine Learning", "machine learning": "Machine Learning",
    "dl": "Deep Learning", "deep learning": "Deep Learning",
    "llm": "LLM", "llms": "LLM", "large language models": "LLM", "large language model": "LLM",
    "genai": "Generative AI", "generative ai": "Generative AI",
    "nlp": "NLP", "natural language processing": "NLP",
    "sklearn": "scikit-learn", "scikit learn": "scikit-learn", "scikit-learn": "scikit-learn",
    "pandas": "pandas", "numpy": "NumPy", "pytorch": "PyTorch", "tensorflow": "TensorFlow",
    "spring": "Spring", "spring boot": "Spring Boot", "springboot": "Spring Boot",
    "linux": "Linux", "unix": "Linux",
    "agile": "Agile", "scrum": "Scrum",
    "etl": "ETL", "elt": "ETL",
    "powerbi": "Power BI", "power bi": "Power BI", "tableau": "Tableau",
    "excel": "Excel", "ms excel": "Excel",
    "dynamics 365": "Dynamics 365", "d365": "Dynamics 365", "microsoft dynamics 365": "Dynamics 365",
    "erp": "ERP", "wms": "WMS",
    "pytest": "pytest", "python": "Python", "java": "Java", "kotlin": "Kotlin",
    "sql": "SQL", "streamlit": "Streamlit", "statsmodels": "statsmodels",
    "claude": "Claude API", "claude api": "Claude API", "anthropic api": "Claude API",
    "active directory": "Active Directory", "sso": "SSO", "rbac": "RBAC",
    "crystal reports": "Crystal Reports", "aws cognito": "AWS Cognito", "cognito": "AWS Cognito",
}

# Skills del CV (nombres canónicos). Se usa para skills.in_my_cv al crear cada skill;
# después se puede ajustar a mano con SQL (UPDATE skills SET in_my_cv = ...).
CV_SKILLS = {
    "VB.NET", "Python", "Java", "JavaScript", "SQL", "T-SQL", ".NET", "ASP.NET", "ASP.NET MVC",
    "React", "REST API", "Microservices", "pandas", "scikit-learn", "statsmodels", "Streamlit",
    "SQL Server", "ETL", "Crystal Reports", "Excel", "Claude API", "LLM", "Machine Learning",
    "AWS", "AWS Cognito", "S3", "Git", "GitHub", "GitHub Actions", "CI/CD", "pytest", "Linux",
    "SSO", "RBAC", "Active Directory", "Agile", "Scrum", "Dynamics 365", "ERP", "WMS",
}
_CV_SKILLS_LOWER = {s.lower() for s in CV_SKILLS}


def canonical_skill(raw_name):
    """
    Devuelve (nombre_canónico, clave_normalizada) o None si el valor no es usable.
    La clave normalizada (minúsculas) es la que garantiza unicidad en la tabla skills.
    """
    if raw_name is None:
        return None
    name = re.sub(r"\s+", " ", str(raw_name)).strip().strip(".,;")
    if not name or len(name) > 60:
        return None
    canonical = SKILL_ALIASES.get(name.lower(), name)
    return canonical, canonical.lower()


def is_cv_skill(canonical_name):
    return canonical_name.lower() in _CV_SKILLS_LOWER
