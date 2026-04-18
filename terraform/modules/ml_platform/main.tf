variable "project_name" { type = string }
variable "environment" { type = string }
variable "aws_region" { type = string }
variable "account_id" { type = string }
variable "eks_cluster_name" { type = string }

locals {
  name_prefix = "${var.project_name}-${var.environment}"
}

# ── ECR Repositories ──────────────────────────────────────────────────────────
resource "aws_ecr_repository" "model_server" {
  name                 = "${local.name_prefix}/model-server"
  image_tag_mutability = "MUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }
}

resource "aws_ecr_repository" "agent" {
  name                 = "${local.name_prefix}/agent"
  image_tag_mutability = "MUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_repository" "mlflow" {
  name                 = "${local.name_prefix}/mlflow"
  image_tag_mutability = "MUTABLE"
}

resource "aws_ecr_repository" "kafka_bridge" {
  name                 = "${local.name_prefix}/kafka-bridge"
  image_tag_mutability = "MUTABLE"
}

# ECR lifecycle policies — keep last 10 images
resource "aws_ecr_lifecycle_policy" "model_server" {
  repository = aws_ecr_repository.model_server.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep last 10 images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 10
      }
      action = { type = "expire" }
    }]
  })
}

# ── IAM role for agent (IRSA) ─────────────────────────────────────────────────
data "aws_iam_openid_connect_provider" "eks" {
  url = "https://oidc.eks.${var.aws_region}.amazonaws.com/id/${var.eks_cluster_name}"
}

resource "aws_iam_role" "agent" {
  name = "${local.name_prefix}-agent-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Federated = data.aws_iam_openid_connect_provider.eks.arn
      }
      Action = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "${replace(data.aws_iam_openid_connect_provider.eks.url, "https://", "")}:sub" = "system:serviceaccount:ml-platform:self-healing-agent"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "agent_policy" {
  name = "${local.name_prefix}-agent-policy"
  role = aws_iam_role.agent.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:PutObject",
          "s3:ListBucket",
        ]
        Resource = [
          "arn:aws:s3:::${local.name_prefix}-mlflow-artifacts",
          "arn:aws:s3:::${local.name_prefix}-mlflow-artifacts/*",
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["ecr:GetAuthorizationToken"]
        Resource = "*"
      },
      {
        Effect = "Allow"
        Action = [
          "ecr:BatchCheckLayerAvailability",
          "ecr:GetDownloadUrlForLayer",
          "ecr:BatchGetImage",
        ]
        Resource = [
          aws_ecr_repository.model_server.arn,
          aws_ecr_repository.agent.arn,
        ]
      },
    ]
  })
}

output "model_server_ecr_url" { value = aws_ecr_repository.model_server.repository_url }
output "agent_ecr_url"        { value = aws_ecr_repository.agent.repository_url }
output "mlflow_ecr_url"       { value = aws_ecr_repository.mlflow.repository_url }
output "kafka_bridge_ecr_url" { value = aws_ecr_repository.kafka_bridge.repository_url }
output "agent_iam_role_arn"   { value = aws_iam_role.agent.arn }
