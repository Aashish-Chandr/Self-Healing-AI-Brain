terraform {
  required_version = ">= 1.5.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.50"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 2.30"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "~> 2.13"
    }
  }

  backend "s3" {
    bucket = "self-healing-ai-terraform-state"
    key    = "prod/terraform.tfstate"
    region = "us-east-1"
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = "self-healing-ai-infra"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}

# ── Data sources ──────────────────────────────────────────────────────────────
data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_caller_identity" "current" {}

# ── Modules ───────────────────────────────────────────────────────────────────
module "networking" {
  source = "./modules/networking"

  project_name        = var.project_name
  environment         = var.environment
  vpc_cidr            = var.vpc_cidr
  availability_zones  = data.aws_availability_zones.available.names
}

module "eks" {
  source = "./modules/eks"

  project_name       = var.project_name
  environment        = var.environment
  vpc_id             = module.networking.vpc_id
  private_subnet_ids = module.networking.private_subnet_ids
  cluster_version    = var.eks_cluster_version

  depends_on = [module.networking]
}

module "data_infrastructure" {
  source = "./modules/data_infrastructure"

  project_name       = var.project_name
  environment        = var.environment
  vpc_id             = module.networking.vpc_id
  private_subnet_ids = module.networking.private_subnet_ids
  db_password        = var.db_password

  depends_on = [module.networking]
}

module "ml_platform" {
  source = "./modules/ml_platform"

  project_name    = var.project_name
  environment     = var.environment
  aws_region      = var.aws_region
  account_id      = data.aws_caller_identity.current.account_id
  eks_cluster_name = module.eks.cluster_name

  depends_on = [module.eks]
}

# ── Outputs ───────────────────────────────────────────────────────────────────
output "eks_cluster_endpoint" {
  description = "EKS cluster endpoint"
  value       = module.eks.cluster_endpoint
}

output "eks_cluster_name" {
  description = "EKS cluster name"
  value       = module.eks.cluster_name
}

output "rds_endpoint" {
  description = "RDS PostgreSQL endpoint"
  value       = module.data_infrastructure.rds_endpoint
  sensitive   = true
}

output "msk_bootstrap_brokers" {
  description = "MSK Kafka bootstrap brokers"
  value       = module.data_infrastructure.msk_bootstrap_brokers
  sensitive   = true
}

output "mlflow_ecr_repository_url" {
  description = "ECR repository URL for MLflow"
  value       = module.ml_platform.mlflow_ecr_url
}

output "model_server_ecr_repository_url" {
  description = "ECR repository URL for model server"
  value       = module.ml_platform.model_server_ecr_url
}

output "agent_ecr_repository_url" {
  description = "ECR repository URL for agent"
  value       = module.ml_platform.agent_ecr_url
}
